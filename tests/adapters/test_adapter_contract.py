#!/usr/bin/env python3
#
# tests/adapters/test_adapter_contract.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DMS_Adapter behaviour per contract: Property 10 (parameter validation) and Property 2 (translation round trip).

The tests run against every registered adapter implementation and against the shared executor with
spy handlers, so a rejected call is proven to have executed nothing.
"""

from __future__ import annotations

import importlib
import shutil
import tempfile
import threading
import time
import typing
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.adapters.base import (
    ApplyGrant,
    Availability,
    DmsAdapter,
    DmsRepr,
    ExecutionNotPermittedError,
    FunctionalError,
    NotTranslatableError,
    OperationCall,
    OperationExecutor,
    TechnicalError,
    sanitize_message,
)
from app.adapters.contract import (
    OPERATIONS,
    Classification,
    OperationDefinition,
    OperationStatus,
    ParameterError,
    Role,
    VersionResult,
)
from app.adapters.registry import ADAPTER_FACTORIES
from app.adapters.simulated import SimulatedDmsAdapter
from app.adapters.v17 import MANAGED_FILES, DmsAdapterV17
from app.adapters.v17.start_set import MANAGED_START_VARIABLES, START_VALUE_DIR
from app.config.volume import ManagedVolume
from app.schemas.domain import ObservationState
from app.settings.registry import ApplyClass, default_registry
from tests.legacy_registry import legacy_registry
from tests.strategies import addresses, domains, keys_for, values_for

EXAMPLES = settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
GRANT = ApplyGrant(change_set_id=1, plan_id="plan-1")
ADAPTER_NAMES = sorted(ADAPTER_FACTORIES)
HASHES = st.text(alphabet="abcdef0123456789$./", min_size=1, max_size=40)
CATEGORIES = st.sampled_from(["smtp", "imap", "spam", "security"])
FINGERPRINTS = st.from_regex(r"[a-f0-9]{64}", fullmatch=True)
LIMITS = st.one_of(st.none(), st.integers(min_value=0, max_value=2**40))
INCOMPATIBLE = {"unexpected": [1]}

VALID_PARAMETERS: dict[str, st.SearchStrategy[dict[str, Any]]] = {
    "detect-version": st.just({}),
    "detect-capabilities": st.just({}),
    "read-service-status": st.just({}),
    "read-state": st.fixed_dictionaries(
        {
            "keys": st.lists(
                st.sampled_from(["spam.greylisting.enabled", "mailbox.a@example.org.quota"]), min_size=1, max_size=5
            )
        }
    ),
    "list-domains": st.just({}),
    "list-mailboxes": st.just({}),
    "list-aliases": st.just({}),
    "detect-config-change": st.fixed_dictionaries({"baseline_fingerprint": FINGERPRINTS}),
    "read-dkim-status": st.fixed_dictionaries({"domain": domains}),
    "read-spam-statistics": st.just({}),
    "read-logs": st.fixed_dictionaries({"category": CATEGORIES, "max_lines": st.integers(1, 2000)}),
    "read-log-tail": st.fixed_dictionaries({"category": CATEGORIES, "max_lines": st.integers(1, 500)}),
    "read-deployment-state": st.just({}),
    "create-mailbox": st.fixed_dictionaries({"address": addresses, "password_hash": HASHES, "quota_bytes": LIMITS}),
    "set-mailbox-password": st.fixed_dictionaries({"address": addresses, "password_hash": HASHES}),
    "delete-mailbox": st.fixed_dictionaries({"address": addresses}),
    "set-alias": st.fixed_dictionaries({"source": addresses, "targets": st.lists(addresses, min_size=1, max_size=5)}),
    "delete-alias": st.fixed_dictionaries({"source": addresses}),
    "set-quota-target": st.fixed_dictionaries({"address": addresses, "limit_bytes": LIMITS}),
    "export-deployment": st.fixed_dictionaries(
        {"settings": st.fixed_dictionaries({"services.opendmarc.enabled": st.booleans()})}
    ),
    "write-start-settings": st.just(
        {
            "settings": {"mail.message_size_limit": 5_000_000, "spam.greylisting.enabled": {"reset": True}},
            "expected_before": {"mail.message_size_limit": None, "spam.greylisting.enabled": "1"},
            "order": ["mail.message_size_limit", "spam.greylisting.enabled"],
        }
    ),
    "restore-start-settings": st.just({"keys": ["mail.message_size_limit"]}),
    "read-start-settings": st.just({"keys": ["mail.message_size_limit"]}),
    "read-running-settings": st.just({"keys": ["mail.message_size_limit"]}),
    "read-quota-usage": st.fixed_dictionaries({"address": addresses}),
    "list-queue": st.just({}),
    "train-spam": st.fixed_dictionaries({"address": addresses, "verdict": st.sampled_from(["spam", "ham"])}),
    "delete-queue-entries": st.fixed_dictionaries(
        {"entry_ids": st.lists(st.from_regex(r"[A-Za-z0-9]{1,32}", fullmatch=True), min_size=1, max_size=5)}
    ),
}


class Spy:
    """Counts handler executions; the result type does not matter for these tests."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, _params: object) -> None:
        self.calls += 1


def spy_executor(availability: Availability = Availability.AVAILABLE) -> tuple[OperationExecutor, Spy]:
    spy = Spy()
    handlers = {definition.name: spy for definition in OPERATIONS}
    return OperationExecutor(handlers, availability=lambda _capability: availability, simulated=True), spy


def names_parameter(error: ParameterError, offending: str) -> bool:
    """The error names the offending parameter, or the path below it for a nested value."""
    return error.parameter == offending or error.parameter.startswith(f"{offending}.")


def call_for(definition: OperationDefinition, parameters: dict[str, Any], **overrides: Any) -> OperationCall:
    arguments: dict[str, Any] = {
        "operation": definition.name,
        "parameters": parameters,
        "role": Role.ADMINISTRATOR,
        "grant": GRANT,
    }
    arguments.update(overrides)
    return OperationCall(**arguments)


@st.composite
def violating_calls(draw: st.DrawFn) -> tuple[OperationDefinition, dict[str, Any], str]:
    """A valid parameter set with exactly one violation, and the parameter that must be named."""
    definition = draw(st.sampled_from(OPERATIONS))
    parameters = dict(draw(VALID_PARAMETERS[definition.name]))
    fields = definition.parameters.model_fields
    options = ["extra"]
    required = [name for name, field in fields.items() if field.is_required()]
    options += ["missing"] if required else []
    options += ["wrong"] if parameters else []
    choice = draw(st.sampled_from(options))
    if choice == "extra":
        name = draw(st.sampled_from(["shell", "command", "extra_flag"]))
        parameters[name] = "x"
        return definition, parameters, name
    if choice == "missing":
        name = draw(st.sampled_from(required))
        parameters.pop(name, None)
        return definition, parameters, name
    name = draw(st.sampled_from(sorted(parameters)))
    parameters[name] = dict(INCOMPATIBLE)
    return definition, parameters, name


# Property 10: parameter validation of the DMS_Adapter


@EXAMPLES
@given(case=violating_calls())
def test_property_10_schema_violation_is_rejected_naming_the_parameter_without_execution(
    case: tuple[OperationDefinition, dict[str, Any], str],
) -> None:
    definition, parameters, offending = case
    executor, spy = spy_executor()
    with pytest.raises(ParameterError) as caught:
        executor.run(call_for(definition, parameters))
    assert names_parameter(caught.value, offending)
    assert caught.value.operation == definition.name
    assert spy.calls == 0


@pytest.mark.parametrize("name", ADAPTER_NAMES)
@EXAMPLES
@given(case=violating_calls())
def test_property_10_registered_adapters_reject_and_leave_their_state_unchanged(
    name: str, case: tuple[OperationDefinition, dict[str, Any], str]
) -> None:
    definition, parameters, offending = case
    adapter = ADAPTER_FACTORIES[name]()
    assert hasattr(adapter, "state"), "an adapter without an observable state needs its own side-effect spy"
    before = adapter.state.snapshot()
    with pytest.raises(ParameterError) as caught:
        adapter.run_operation(call_for(definition, parameters))
    assert names_parameter(caught.value, offending)
    assert adapter.state.snapshot() == before


@EXAMPLES
@given(data=st.data())
def test_property_10_valid_parameters_are_not_rejected_by_the_schema_check(data: st.DataObject) -> None:
    definition = data.draw(st.sampled_from([op for op in OPERATIONS if op.apply_class is not ApplyClass.UNSUPPORTED]))
    parameters = data.draw(VALID_PARAMETERS[definition.name])
    executor, spy = spy_executor()
    result = executor.run(call_for(definition, parameters))
    assert spy.calls == 1
    assert result.operation == definition.name


@EXAMPLES
@given(data=st.data())
def test_property_10_schema_conformity_alone_grants_no_execution(data: st.DataObject) -> None:
    definition = data.draw(st.sampled_from([op for op in OPERATIONS if op.apply_class is not ApplyClass.UNSUPPORTED]))
    parameters = data.draw(VALID_PARAMETERS[definition.name])
    executor, spy = spy_executor()
    if definition.classification is Classification.CONFIGURATION:
        with pytest.raises(ExecutionNotPermittedError):
            executor.run(call_for(definition, parameters, grant=None))
    if definition.required_role is not Role.READ_ONLY:
        with pytest.raises(ExecutionNotPermittedError):
            executor.run(call_for(definition, parameters, role=Role.READ_ONLY))
    blocked, blocked_spy = spy_executor(Availability.UNAVAILABLE)
    answer = blocked.run(call_for(definition, parameters))
    assert answer.status is OperationStatus.UNSUPPORTED
    assert answer.technical_error == "unsupported_operation"
    assert spy.calls == 0
    assert blocked_spy.calls == 0


def test_unknown_capability_blocks_configuration_but_not_reads() -> None:
    executor, spy = spy_executor(Availability.UNKNOWN)
    read = next(op for op in OPERATIONS if op.name == "list-mailboxes")
    change = next(op for op in OPERATIONS if op.name == "create-mailbox")
    executor.run(call_for(read, {}))
    assert spy.calls == 1
    answer = executor.run(call_for(change, {"address": "a@example.org", "password_hash": "x"}))
    assert answer.status is OperationStatus.UNSUPPORTED
    assert spy.calls == 1


def test_operations_without_a_proven_channel_answer_unsupported_without_execution() -> None:
    executor, spy = spy_executor()
    fixed = {
        "read-quota-usage": {"address": "a@example.org"},
        "train-spam": {"address": "a@example.org", "verdict": "spam"},
        "delete-queue-entries": {"entry_ids": ["ABC123"]},
    }
    for definition in OPERATIONS:
        if definition.apply_class is not ApplyClass.UNSUPPORTED:
            continue
        answer = executor.run(call_for(definition, fixed[definition.name]))
        assert answer.status is OperationStatus.UNSUPPORTED
        assert answer.simulated is True
    assert spy.calls == 0


def test_a_name_outside_the_contract_is_answered_unsupported_without_execution() -> None:
    executor, spy = spy_executor()
    answer = executor.run(OperationCall(operation="run-shell", parameters={"cmd": "id"}, role=Role.ADMINISTRATOR))
    assert answer.status is OperationStatus.UNSUPPORTED
    assert spy.calls == 0


# Results: status, duration, sanitized message, separate error codes, time limit


def _executor_with(handler: Any, *, timeout: float = 5.0, max_running: int = 8) -> OperationExecutor:
    return OperationExecutor(
        {"create-mailbox": handler, "list-mailboxes": handler},
        availability=lambda _capability: Availability.AVAILABLE,
        simulated=False,
        timeout_for=lambda _definition: timeout,
        max_running=max_running,
    )


CREATE = next(op for op in OPERATIONS if op.name == "create-mailbox")
LIST = next(op for op in OPERATIONS if op.name == "list-mailboxes")
CREATE_PARAMETERS = {"address": "a@example.org", "password_hash": "$6$salt$secrethash"}


def test_functional_and_technical_errors_use_separate_codes() -> None:
    def functional(_params: object) -> None:
        raise FunctionalError("mailbox_exists")

    def technical(_params: object) -> None:
        raise TechnicalError("interface_unreachable", "no route")

    first = _executor_with(functional).run(call_for(CREATE, CREATE_PARAMETERS))
    assert (first.status, first.functional_error, first.technical_error) == (
        OperationStatus.FAILED,
        "mailbox_exists",
        None,
    )
    second = _executor_with(technical).run(call_for(CREATE, CREATE_PARAMETERS))
    assert (second.status, second.functional_error, second.technical_error) == (
        OperationStatus.FAILED,
        None,
        "interface_unreachable",
    )
    assert first.simulated is False


def test_an_error_code_outside_the_contract_does_not_pass_as_a_business_error() -> None:
    def invented(_params: object) -> None:
        raise FunctionalError("something_else")

    answer = _executor_with(invented).run(call_for(CREATE, CREATE_PARAMETERS))
    assert answer.functional_error is None
    assert answer.technical_error == "unexpected_response"


def test_the_version_lock_keeps_its_code_and_state_and_an_unknown_code_drops_the_detail() -> None:
    def locked(_params: object) -> None:
        raise TechnicalError("version_unconfirmed", "probes could not reach DMS", detail="unreachable")

    def invented(_params: object) -> None:
        raise TechnicalError("something_else", "boom", detail="unreachable")

    answer = _executor_with(locked).run(call_for(LIST, {}))
    assert (answer.status, answer.technical_error, answer.technical_detail) == (
        OperationStatus.FAILED,
        "version_unconfirmed",
        "unreachable",
    )
    other = _executor_with(invented).run(call_for(LIST, {}))
    assert (other.technical_error, other.technical_detail) == ("unexpected_response", None)


def test_messages_are_sanitized_and_implementation_errors_stay_out_of_the_result() -> None:
    def leaking(_params: object) -> None:
        raise TechnicalError("interface_unreachable", "failed for $6$salt$secrethash\nnext line")

    answer = _executor_with(leaking).run(call_for(CREATE, CREATE_PARAMETERS))
    assert "secrethash" not in answer.message
    assert "\n" not in answer.message

    def broken(_params: object) -> None:
        message = "internal path /etc/secret"
        raise RuntimeError(message)

    crashed = _executor_with(broken).run(call_for(CREATE, CREATE_PARAMETERS))
    assert crashed.technical_error == "unexpected_response"
    assert "/etc/secret" not in crashed.message
    assert sanitize_message("x" * 1000) == "x" * 300


@pytest.mark.parametrize(
    "stored", ["$2b$12$abcdefghij", "$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA", "$scrypt$ln=16$abc"]
)
def test_sanitized_messages_hide_hash_formats_of_other_stored_hashes(stored: str) -> None:
    cleaned = sanitize_message(f"conflicts with stored {stored} of another mailbox")
    assert stored.rsplit("$", maxsplit=1)[-1] not in cleaned
    assert "[removed]" in cleaned


def test_a_call_does_not_print_its_parameters_so_a_hash_stays_out_of_logs() -> None:
    call = OperationCall(
        operation="create-mailbox",
        parameters={"address": "a@example.org", "password_hash": "$6$salt$verysecrethash"},
        role=Role.ADMINISTRATOR,
    )
    assert "verysecrethash" not in repr(call)
    assert "verysecrethash" not in str(call)


def test_a_result_that_does_not_match_the_contract_type_is_a_technical_error() -> None:
    answer = _executor_with(lambda _p: "not a list").run(call_for(LIST, {}))
    assert answer.status is OperationStatus.FAILED
    assert answer.technical_error == "unexpected_response"


def test_the_contract_time_limit_ends_a_slow_operation() -> None:
    release = threading.Event()
    finished = threading.Event()

    def slow(_params: object) -> list[object]:
        release.wait(timeout=5)
        finished.set()
        return []

    answer = _executor_with(slow, timeout=0.05).run(call_for(LIST, {}))
    assert not finished.is_set()
    release.set()
    assert answer.status is OperationStatus.TIMED_OUT
    assert answer.technical_error == "timeout"
    assert "undetermined" in answer.message
    assert finished.wait(timeout=5)


def test_timed_out_handlers_keep_their_slot_until_they_end_and_a_full_executor_runs_nothing_more() -> None:
    release = threading.Event()
    started: list[int] = []

    def slow(_params: object) -> list[object]:
        started.append(1)
        release.wait(timeout=5)
        return []

    bound = 2
    executor = _executor_with(slow, timeout=0.05, max_running=bound)
    first = [executor.run(call_for(LIST, {})) for _ in range(bound)]
    refused = executor.run(call_for(LIST, {}))
    assert {answer.status for answer in first} == {OperationStatus.TIMED_OUT}
    assert refused.status is OperationStatus.FAILED
    assert refused.technical_error == "interface_unreachable"
    assert len(started) == bound
    release.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        answer = executor.run(call_for(LIST, {}))
        if answer.status is OperationStatus.SUCCEEDED:
            break
    assert answer.status is OperationStatus.SUCCEEDED


def test_a_successful_result_carries_status_duration_and_no_error() -> None:
    answer = _executor_with(lambda _p: []).run(call_for(LIST, {}))
    assert answer.status is OperationStatus.SUCCEEDED
    assert answer.duration_ms >= 0
    assert answer.functional_error is None
    assert answer.technical_error is None


# Property 2: canonical model translation round trip per DMS version
REGISTRY = default_registry()
READABLE = [definition for definition in REGISTRY.definitions if definition.readable_actual]
V17 = "v17"
CREDENTIAL = {V17: "{SHA512-CRYPT}$6$salt$abcdefghijklmnopqrstuvwxyz"}
PROPERTY_2_NAMES = [*ADAPTER_NAMES, V17]
FILE_BACKED_PREFIXES = ("mailbox.", "alias.", "regex-alias.")
_VOLUMES: list[Path] = []


@pytest.fixture(scope="module", autouse=True)
def _remove_v17_volumes() -> Iterator[None]:
    yield
    for root in _VOLUMES:
        shutil.rmtree(root, ignore_errors=True)
    _VOLUMES.clear()


def _adapter_of(name: str) -> Any:
    if name != V17:
        return ADAPTER_FACTORIES[name]()
    root = Path(tempfile.mkdtemp(prefix="dms-v17-property-"))
    _VOLUMES.append(root)
    return DmsAdapterV17(
        ManagedVolume(root, MANAGED_FILES), version=lambda: VersionResult(version="17.0.0", confirmed=True)
    )


def _is_file_backed(name: str, key: str) -> bool:
    return name != V17 or key.startswith(FILE_BACKED_PREFIXES)


@pytest.mark.parametrize("name", PROPERTY_2_NAMES)
@pytest.mark.parametrize("definition", READABLE, ids=lambda definition: definition.key)
@EXAMPLES
@given(data=st.data())
def test_property_2_translation_round_trip_for_every_readable_setting(
    name: str, definition: Any, data: st.DataObject
) -> None:
    adapter = _adapter_of(name)
    key = data.draw(keys_for(definition))
    value = data.draw(values_for(definition))
    if not _is_file_backed(name, key):
        # The real adapter writes only the managed files; deployment settings go out through the export.
        with pytest.raises(NotTranslatableError):
            adapter.to_dms(key, value)
        return
    back = adapter.from_dms(key, adapter.to_dms(key, value))
    assert back.state is ObservationState.KNOWN
    assert back.value == value
    assert back.key == key


@pytest.mark.parametrize("name", PROPERTY_2_NAMES)
@EXAMPLES
@given(address=addresses, limit=st.integers(min_value=1, max_value=2**40), flag=st.booleans(), data=st.data())
def test_property_2_values_written_by_operations_read_back_through_read_state(
    name: str, address: str, limit: int, flag: bool, data: st.DataObject
) -> None:
    adapter = _adapter_of(name)
    source = f"x{address}"
    targets = data.draw(st.lists(addresses, min_size=1, max_size=3, unique=True))
    calls = [
        ("create-mailbox", {"address": address, "password_hash": CREDENTIAL.get(name, "h"), "quota_bytes": limit}),
        ("set-alias", {"source": source, "targets": targets}),
    ]
    if name != V17:
        # No default-registry setting is a Container_Recreate setting any more; the export path needs the legacy one.
        exporter = SimulatedDmsAdapter(registry=legacy_registry())
        call = call_for(
            next(op for op in OPERATIONS if op.name == "export-deployment"),
            {"settings": {"services.opendmarc.enabled": flag}},
        )
        assert exporter.run_operation(call).status is OperationStatus.SUCCEEDED
    for operation_name, parameters in calls:
        answer = adapter.run_operation(call_for(next(op for op in OPERATIONS if op.name == operation_name), parameters))
        assert answer.status is OperationStatus.SUCCEEDED
    alias_key = f"alias.{source}.targets"
    keys = [f"mailbox.{address}.quota", f"mailbox.{address}.exists", alias_key]
    values = adapter.read_state(keys)
    assert values[alias_key].value == targets
    assert values[f"mailbox.{address}.quota"].value == limit
    assert values[f"mailbox.{address}.exists"].value is True


START_VARIABLES = list(MANAGED_START_VARIABLES.values())


def _start_adapter_of(name: str) -> tuple[Any, Path | None]:
    if name != V17:
        return ADAPTER_FACTORIES[name](), None
    root = Path(tempfile.mkdtemp(prefix="dms-v17-start-"))
    _VOLUMES.append(root)
    (root / START_VALUE_DIR).mkdir(mode=0o755)
    files = (*MANAGED_FILES, *(f"{START_VALUE_DIR}/{variable.name}" for variable in START_VARIABLES))
    version = VersionResult(version="17.0.0", confirmed=True)
    return DmsAdapterV17(ManagedVolume(root, files), version=lambda: version), root


def _run_start(adapter: Any, operation: str, parameters: dict[str, Any]) -> Any:
    return adapter.run_operation(call_for(next(op for op in OPERATIONS if op.name == operation), parameters))


def test_property_2_start_variables_map_to_distinct_value_files() -> None:
    names = {v.name for v in START_VARIABLES}
    assert len(names) == len({v.logical_key for v in START_VARIABLES}) == len(START_VARIABLES)
    assert all(v.name == v.name.upper() and "/" not in v.name for v in START_VARIABLES)


@pytest.mark.parametrize("name", PROPERTY_2_NAMES)
@pytest.mark.parametrize("variable", START_VARIABLES, ids=lambda variable: variable.logical_key)
@EXAMPLES
@given(data=st.data())
def test_property_2_start_values_round_trip_through_the_translation_and_the_value_file_text(
    name: str, variable: Any, data: st.DataObject
) -> None:
    definition, _ = REGISTRY.lookup(variable.logical_key)
    value = data.draw(values_for(definition))
    adapter, root = _start_adapter_of(name)
    key = variable.logical_key
    representation = adapter.to_dms(key, value)
    assert (representation.target, representation.name) == ("file:start", variable.name)
    assert variable.decode(variable.encode(value)) == value
    assert representation.value == variable.encode(value)
    back = adapter.from_dms(key, representation)
    assert (back.state, back.value) == (ObservationState.KNOWN, value)
    # The Apply's own operations store exactly the translated text and read it back as the value.
    written = _run_start(
        adapter, "write-start-settings", {"settings": {key: value}, "expected_before": {key: None}, "order": [key]}
    )
    assert written.status is OperationStatus.SUCCEEDED
    stored = (
        (root / START_VALUE_DIR / variable.name).read_text()
        if root is not None
        else adapter.state.start_values[variable.name]
    )
    assert stored == representation.value
    reading = _run_start(adapter, "read-start-settings", {"keys": [key]}).data[0]
    assert (reading.state, reading.value) == ("known", value)


@pytest.mark.parametrize("variable", START_VARIABLES, ids=lambda variable: variable.logical_key)
@EXAMPLES
@given(data=st.data())
def test_property_2_the_simulated_adapter_translates_start_values_like_the_v17_adapter(
    variable: Any, data: st.DataObject
) -> None:
    definition, _ = REGISTRY.lookup(variable.logical_key)
    value = data.draw(values_for(definition))
    key = variable.logical_key
    simulated, _ = _start_adapter_of("simulated")
    v17, _ = _start_adapter_of(V17)
    assert simulated.to_dms(key, value) == v17.to_dms(key, value)


@pytest.mark.parametrize("name", ADAPTER_NAMES)
@pytest.mark.parametrize(
    ("key", "foreign"),
    [
        ("spam.greylisting.enabled", DmsRepr(target="env", name="RSPAMD_LEARN", value="1")),
        ("services.rspamd.enabled", DmsRepr(target="env", name="ENABLE_CLAMAV", value="1")),
        ("mailbox.a@example.org.quota", DmsRepr(target="file:dovecot-quotas.cf", name="b@example.org", value="1k")),
        ("mailbox.a@example.org.quota", DmsRepr(target="file:postfix-accounts.cf", name="a@example.org", value="1k")),
        (
            "mailbox.a@example.org.exists",
            DmsRepr(target="file:postfix-accounts.cf", name="b@example.org", value="present"),
        ),
        (
            "alias.x@example.org.targets",
            DmsRepr(target="file:postfix-virtual.cf", name="y@example.org", value="a@example.org"),
        ),
    ],
)
def test_a_representation_of_another_location_is_not_read_back_as_known(name: str, key: str, foreign: DmsRepr) -> None:
    assert ADAPTER_FACTORIES[name]().from_dms(key, foreign).state is ObservationState.UNKNOWN


@pytest.mark.parametrize("name", ADAPTER_NAMES)
@pytest.mark.parametrize(
    ("text", "limit"),
    [
        ("0", 0),
        ("0B", 0),
        ("7B", 7),
        ("3k", 3 * 1024),
        ("2M", 2 * 1024**2),
        ("1G", 1024**3),
        ("1T", 1024**4),
        ("", None),
        ("1", None),
        ("1K", None),
        ("1m", None),
        ("-1B", None),
        ("1.5M", None),
        ("B", None),
        (" 1B", None),
        ("1B\n", None),
        ("\u0661B", None),
    ],
)
def test_quota_text_read_back_follows_the_dms_unit_table(name: str, text: str, limit: int | None) -> None:
    adapter = ADAPTER_FACTORIES[name]()
    foreign = DmsRepr(target="file:dovecot-quotas.cf", name="a@example.org", value=text)
    value = adapter.from_dms("mailbox.a@example.org.quota", foreign)
    if limit is None:
        assert value.state is ObservationState.UNKNOWN
    else:
        assert value.state is ObservationState.KNOWN
        assert value.value == limit


@pytest.mark.parametrize("name", ADAPTER_NAMES)
@pytest.mark.parametrize(("limit", "text"), [(0, "0"), (1, "1B"), (2048, "2048B")])
def test_quota_limit_is_written_in_bytes(name: str, limit: int, text: str) -> None:
    assert ADAPTER_FACTORIES[name]().to_dms("mailbox.a@example.org.quota", limit).value == text


@pytest.mark.parametrize("name", ADAPTER_NAMES)
def test_read_state_rejects_an_unregistered_key_as_a_parameter_error(name: str) -> None:
    adapter = ADAPTER_FACTORIES[name]()
    read_state = next(op for op in OPERATIONS if op.name == "read-state")
    with pytest.raises(ParameterError, match=r"not\.a\.key"):
        adapter.run_operation(call_for(read_state, {"keys": ["spam.greylisting.enabled", "not.a.key"]}))


@pytest.mark.parametrize("name", ADAPTER_NAMES)
def test_read_state_answers_unknown_for_a_registered_key_without_an_actual_value(name: str) -> None:
    adapter = ADAPTER_FACTORIES[name]()
    read_state = next(op for op in OPERATIONS if op.name == "read-state")
    answer = adapter.run_operation(call_for(read_state, {"keys": ["mailbox.a@example.org.quota"]}))
    assert answer.status is OperationStatus.SUCCEEDED
    assert answer.data[0].state is ObservationState.UNKNOWN


def test_a_write_that_timed_out_may_still_take_effect_and_the_result_says_undetermined() -> None:
    release = threading.Event()
    applied = threading.Event()

    def blocked_write(_params: object) -> Any:
        release.wait(timeout=5)
        applied.set()
        return {"applied": True}

    answer = _executor_with(blocked_write, timeout=0.05).run(call_for(CREATE, CREATE_PARAMETERS))
    assert answer.status is OperationStatus.TIMED_OUT
    assert "undetermined" in answer.message
    assert not applied.is_set()
    release.set()
    assert applied.wait(timeout=5)


PROTOCOL_IMPLEMENTATIONS = [
    ("app.adapters.simulated", "SimulatedDmsAdapter"),
    ("app.adapters.v17", "DmsAdapterV17"),
    ("app.adapters.incompatible", "IncompatibleDmsAdapter"),
    ("app.services.actual_snapshot", "SnapshotAdapter"),
    ("tests.apply.support", "FaultyAdapter"),
    ("tests.adapters.test_capability_detector", "FakeAdapter"),
    ("tests.services.test_timeseries_real", "_RealAdapter"),
    ("tests.services.test_timeseries_real", "_NoLive"),
]


@pytest.mark.parametrize(("module", "name"), PROTOCOL_IMPLEMENTATIONS)
def test_every_class_that_stands_in_for_the_dms_adapter_implements_the_whole_protocol(module: str, name: str) -> None:
    implementation = getattr(importlib.import_module(module), name)
    methods = [
        member for member in typing.get_protocol_members(DmsAdapter) if callable(getattr(DmsAdapter, member, None))
    ]
    assert "wait_for_writers" in methods
    assert [member for member in methods if not callable(getattr(implementation, member, None))] == []
