#!/usr/bin/env python3
#
# app/adapters/v17/start_operations.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The start-settings operations of the DMS 17 adapter over the managed volume: write, read and running state.

One value file per variable below the managed directory. A write compares every file with the state the Apply
observed, changes the files in the given order under one volume lock and, on a failure, puts back only what the
journal proves this run wrote; the state it reports is read back from the volume, never assumed.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass

from app.adapters.base import DmsRepr, FunctionalError, TechnicalError
from app.adapters.contract import (
    ResetMarker,
    RestoreStartSettingsParams,
    RunningSettingReading,
    StartSettingReading,
    StartWriteResult,
    StartWriteState,
    WriteStartSettingsParams,
)
from app.adapters.v17.start_probe import RunningObservation
from app.adapters.v17.start_set import (
    FIXED_SERVICE_VARIABLES,
    RESET,
    START_VALUE_DIR,
    START_VARIABLE_BY_KEY,
    StartValueError,
    StartVariable,
    classify_value_source,
    render_managed_values,
    write_order,
)
from app.config.manager import ConflictError, UnsafeTargetError
from app.config.volume import LockTimeoutError, ManagedVolume
from app.schemas.domain import SettingScalar, SettingValue, known_setting, unknown_setting
from app.settings.registry import SettingValueError

log = logging.getLogger(__name__)
START_TARGET = "file:start"
# The change set of the Apply a handler runs for; the volume itself keeps its change set private.
APPLY_CHANGE_SET: ContextVar[int | None] = ContextVar("start_apply_change_set", default=None)
type RunningProbe = Callable[[], RunningObservation]


def start_file(variable: StartVariable) -> str:
    return f"{START_VALUE_DIR}/{variable.name}"


@dataclass(frozen=True)
class _Target:
    key: str
    file: str
    text: str | None
    before: str | None


def _unknown(key: str, error: str) -> StartSettingReading:
    return StartSettingReading(key=key, state="unknown", error=error)


def start_variable(key: str) -> StartVariable:
    """The managed start variable of a Logical_Key; FunctionalError ``setting_not_managed`` for any other key."""
    variable = START_VARIABLE_BY_KEY.get(key)
    if variable is None:
        message = f"{key} is not a managed start setting"
        raise FunctionalError("setting_not_managed", message)
    return variable


def start_to_dms(key: str, variable: StartVariable, value: object) -> DmsRepr:
    """The value-file representation of a registry value; SettingValueError when it is no valid start value."""
    try:
        return DmsRepr(target=START_TARGET, name=variable.name, value=variable.render(value))
    except StartValueError as error:
        raise SettingValueError(key, str(error)) from error


def start_from_dms(key: str, variable: StartVariable, representation: DmsRepr) -> SettingValue:
    """The registry value of a value-file representation; unknown when it is another file or not a valid value."""
    if (representation.target, representation.name) != (START_TARGET, variable.name):
        return unknown_setting(key)
    try:
        return known_setting(key, variable.parse(representation.value))
    except StartValueError:
        return unknown_setting(key)


def render_start_value(key: str, value: SettingScalar | ResetMarker) -> tuple[str, str | None]:
    """The (value file, text) of one target value; text None removes the file. FunctionalError ``invalid_value``."""
    try:
        [(file, text)] = render_managed_values({key: RESET if isinstance(value, ResetMarker) else value})
    except StartValueError as error:
        raise FunctionalError("invalid_value", str(error)) from error
    return file, text


def plan_start_write(
    stored: Mapping[str, str], target: Mapping[str, SettingScalar | ResetMarker]
) -> WriteStartSettingsParams:
    """The batch for ``write-start-settings`` from the stored value files (variable name to text, missing = absent).

    Raises FunctionalError ``setting_not_managed``, ``invalid_value``, ``baseline_unknown`` (a stored file
    is not a valid value) or ``no_safe_write_order``; nothing is written.
    """
    for key, value in target.items():
        start_variable(key)
        render_start_value(key, value)
    before: dict[str, SettingScalar] = {}
    for key, variable in START_VARIABLE_BY_KEY.items():
        if variable.name not in stored:
            continue
        try:
            before[key] = variable.parse(stored[variable.name])
        except StartValueError as error:
            message = f"{variable.name} holds no valid value; the basis of the write is unknown"
            raise FunctionalError("baseline_unknown", message) from error
    order = write_order(
        before, {key: RESET if isinstance(value, ResetMarker) else value for key, value in target.items()}
    )
    if order is None:
        message = "no write order keeps every intermediate state valid"
        raise FunctionalError("no_safe_write_order", message)
    return WriteStartSettingsParams(
        settings=dict(target),
        expected_before={key: stored.get(START_VARIABLE_BY_KEY[key].name) for key in order},
        order=order,
    )


class StartSettingsOperations:
    """``write-start-settings``, ``read-start-settings`` and ``read-running-settings``."""

    def __init__(self, volume: ManagedVolume, *, running: RunningProbe | None = None) -> None:
        self._volume = volume
        self._running = running

    def write(self, params: WriteStartSettingsParams) -> StartWriteResult:
        targets = self._targets(params)
        try:
            with self._volume.lock():
                return self._write_locked(targets)
        except LockTimeoutError as error:
            raise TechnicalError("timeout", str(error)) from error

    def prepare_write(self, target: Mapping[str, SettingScalar | ResetMarker]) -> WriteStartSettingsParams:
        """The batch for the target values, planned from the value files as they are stored now."""
        stored: dict[str, str] = {}
        for variable in START_VARIABLE_BY_KEY.values():
            try:
                text = self._volume.read_optional(start_file(variable))
            except (UnsafeTargetError, OSError, ValueError) as error:
                message = f"{variable.name} could not be read; the basis of the write is unknown"
                raise FunctionalError("baseline_unknown", message) from error
            if text is not None:
                stored[variable.name] = text
        return plan_start_write(stored, target)

    def restore(self, params: RestoreStartSettingsParams) -> StartWriteResult:
        """Put the files of an Apply's earlier write back; a file the volume does not prove to be that write stays."""
        change_set = APPLY_CHANGE_SET.get()
        if change_set is None:
            raise TechnicalError("unexpected_response", "no change set is in scope; nothing was restored")
        files = {}
        for key in params.keys:
            files[key] = start_file(start_variable(key))
        rolled_back, unclear = [], []
        try:
            with self._volume.lock():
                for key in reversed(params.keys):
                    try:
                        self._volume.restore(change_set, [files[key]])
                    except Exception:
                        log.warning("restoring the start value %s failed", key, exc_info=True)
                        unclear.append(key)
                    else:
                        rolled_back.append(key)
        except LockTimeoutError as error:
            raise TechnicalError("timeout", str(error)) from error
        state = StartWriteState.UNCLEAR if unclear else StartWriteState.ROLLED_BACK
        result = StartWriteResult(state=state, rolled_back=rolled_back, unclear=unclear)
        if unclear:
            message = f"{len(unclear)} of {len(params.keys)} start values could not be restored"
            raise FunctionalError("external_change", message, data=result)
        return result

    def read(self, keys: list[str]) -> list[StartSettingReading]:
        return [self._read_one(key) for key in keys]

    def running(self, keys: list[str]) -> list[RunningSettingReading]:
        observation: RunningObservation | None = None
        readings = []
        for key in keys:
            variable = START_VARIABLE_BY_KEY.get(key)
            covers = None if variable is None else variable.covers or None
            if variable is None or variable.observation == "none" or self._running is None:
                readings.append(RunningSettingReading(key=key, state="not_observable", covers=covers))
                continue
            observation = observation or self._running()
            if observation.key != key:
                readings.append(RunningSettingReading(key=key, state="not_observable", covers=covers))
                continue
            readings.append(
                RunningSettingReading(
                    key=key,
                    state=observation.state,
                    value=observation.value,
                    started_at=observation.started_at,
                    observed_at=observation.observed_at,
                    source=observation.source,
                    covers=covers,
                )
            )
        return readings

    def _targets(self, params: WriteStartSettingsParams) -> list[_Target]:
        """Validate every value before anything is written."""
        targets = []
        for key in params.order:
            start_variable(key)
            file, text = render_start_value(key, params.settings[key])
            targets.append(_Target(key, file, text, params.expected_before[key]))
        return targets

    def _write_locked(self, targets: list[_Target]) -> StartWriteResult:
        self._check_expected(targets)
        done: list[_Target] = []
        for target in targets:
            try:
                changed = self._apply(target)
            except Exception as error:
                log.warning("writing the start value %s failed", target.key, exc_info=True)
                raise self._abort(targets, done, target, error) from error
            if changed:
                done.append(target)
        return StartWriteResult(
            state=StartWriteState.APPLIED,
            written=[t.key for t in done if t.text is not None],
            removed=[t.key for t in done if t.text is None],
        )

    def _apply(self, target: _Target) -> bool:
        text = target.text
        if text is None:
            return self._volume.remove(target.file)
        self._volume.update(target.file, lambda _current: text)
        return True

    def _check_expected(self, targets: list[_Target]) -> None:
        unchanged = StartWriteResult(state=StartWriteState.UNCHANGED)
        for target in targets:
            try:
                found = self._volume.read_optional(target.file)
            except UnsafeTargetError as error:
                raise FunctionalError("unsafe_target", str(error), data=unchanged) from error
            except (OSError, ValueError) as error:
                message = f"{target.file} could not be read; nothing was written"
                raise TechnicalError("unexpected_response", message, data=unchanged) from error
            if found != target.before:
                message = f"{target.file} differs from the state observed before; nothing was written"
                raise FunctionalError("external_change", message, data=unchanged)

    def _abort(
        self, targets: list[_Target], done: list[_Target], failing: _Target, error: Exception
    ) -> FunctionalError | TechnicalError:
        touched = [*done, failing]
        self._compensate(touched)
        result = self._read_back(touched, done)
        total, written = len(targets), len(done)
        if result.state is StartWriteState.UNCHANGED:
            message = f"nothing was changed: {error}"
        elif result.state is StartWriteState.ROLLED_BACK:
            message = f"{written} of {total} start values were written and restored: {error}"
        elif result.state is StartWriteState.RESIDUAL:
            message = f"{written} of {total} start values were written; {len(result.residual)} could not be restored"
        else:
            message = f"{written} of {total} start values were written; the state of {len(result.unclear)} is unclear"
        if isinstance(error, ConflictError):
            return FunctionalError("external_change", message, data=result)
        if isinstance(error, UnsafeTargetError):
            return FunctionalError("unsafe_target", message, data=result)
        return TechnicalError("unexpected_response", message, data=result)

    def _compensate(self, touched: list[_Target]) -> None:
        """Restore in reverse order; the volume changes a file only while it holds what this change set wrote."""
        change_set = APPLY_CHANGE_SET.get()
        if change_set is None:
            return
        for target in reversed(touched):
            try:
                self._volume.restore(change_set, [target.file])
            except Exception:
                log.warning("restoring the start value %s failed", target.key, exc_info=True)

    def _read_back(self, touched: list[_Target], done: list[_Target]) -> StartWriteResult:
        rolled_back, residual, unclear = [], [], []
        for target in touched:
            try:
                found = self._volume.read_optional(target.file)
            except Exception:
                log.warning("reading back the start value %s failed", target.key, exc_info=True)
                unclear.append(target.key)
                continue
            if found == target.before:
                if target in done:
                    rolled_back.append(target.key)
            elif found == target.text:
                residual.append(target.key)
            else:
                unclear.append(target.key)
        if unclear:
            state = StartWriteState.UNCLEAR
        elif residual:
            state = StartWriteState.RESIDUAL
        else:
            state = StartWriteState.ROLLED_BACK if rolled_back else StartWriteState.UNCHANGED
        return StartWriteResult(
            state=state,
            written=[t.key for t in done if t.text is not None],
            removed=[t.key for t in done if t.text is None],
            rolled_back=rolled_back,
            residual=residual,
            unclear=unclear,
        )

    def _read_one(self, key: str) -> StartSettingReading:
        variable = START_VARIABLE_BY_KEY.get(key)
        if variable is None:
            return _unknown(key, "setting_not_managed")
        try:
            text = self._volume.read_optional(start_file(variable))
        except UnsafeTargetError:
            return _unknown(key, "unsafe_target")
        except UnicodeDecodeError:
            return _unknown(key, "invalid_value_file")
        except OSError:
            return _unknown(key, "unreadable")
        return read_start_text(key, variable, text)


def read_start_text(key: str, variable: StartVariable, text: str | None) -> StartSettingReading:
    """The reading of one value file text; a fixed service switch without a file is unknown, never its default."""
    if text is None and key in FIXED_SERVICE_VARIABLES:
        return _unknown(key, "value_file_missing")
    try:
        value = None if text is None else variable.parse(text)
        source = classify_value_source(variable.name, text)
    except StartValueError:
        return _unknown(key, "invalid_value_file")
    return StartSettingReading(key=key, state="known", value=value, value_source=source)
