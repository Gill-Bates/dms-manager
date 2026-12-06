#!/usr/bin/env python3
#
# app/adapters/simulated_start.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The start-settings operations of the simulated adapter over its in-memory value files.

It follows the DMS 17 adapter's contract and validators, so a test sees the same results, but nothing here is
evidence of DMS behaviour. ``recreate`` adopts the stored values into the running state, ``restart`` adopts nothing.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from app.adapters.base import FunctionalError, TechnicalError
from app.adapters.contract import (
    ResetMarker,
    RestoreStartSettingsParams,
    RunningSettingReading,
    StartSettingReading,
    StartWriteResult,
    StartWriteState,
    WriteStartSettingsParams,
)
from app.adapters.v17.start_operations import START_VARIABLE_BY_KEY, plan_start_write, read_start_text
from app.adapters.v17.start_set import (
    FIXED_SERVICE_VARIABLES,
    MANAGED_START_VARIABLES,
    RESET,
    StartValueError,
    render_managed_values,
)
from app.schemas.domain import SettingScalar

if TYPE_CHECKING:
    from app.adapters.simulated import SimulatedState


def default_running_values() -> dict[str, SettingScalar]:
    """The values a mail server runs with while no start value is stored."""
    return {v.logical_key: v.decode(v.dms_default) for v in MANAGED_START_VARIABLES.values()}


@dataclass(frozen=True)
class _Target:
    key: str
    name: str
    text: str | None
    before: str | None


class SimulatedStartSettings:
    """Write, restore and read the simulated start values and the running state they are adopted into."""

    def __init__(self, state: SimulatedState, lock: threading.RLock) -> None:
        self._state = state
        self._lock = lock
        # Called with the Logical_Key after each value file of a write changed; a test may recreate or fail here.
        self.after_file_written: Callable[[str], None] | None = None
        self._written: dict[str, tuple[str | None, str | None]] = {}

    def write(self, params: WriteStartSettingsParams) -> StartWriteResult:
        targets = self._targets(params)
        with self._lock:
            values = self._state.start_values
            if any(values.get(t.name) != t.before for t in targets):
                message = "a start value differs from the state observed before; nothing was written"
                raise FunctionalError(
                    "external_change", message, data=StartWriteResult(state=StartWriteState.UNCHANGED)
                )
            self._written = {}
            done: list[_Target] = []
            for target in targets:
                try:
                    self._store(target)
                    done.append(target)
                    if self.after_file_written is not None:
                        self.after_file_written(target.key)
                except Exception as error:
                    raise self._abort(targets, done, target, error) from error
            return StartWriteResult(
                state=StartWriteState.APPLIED,
                written=[t.key for t in done if t.text is not None],
                removed=[t.key for t in done if t.text is None],
            )

    def prepare_write(self, target: Mapping[str, SettingScalar | ResetMarker]) -> WriteStartSettingsParams:
        with self._lock:
            return plan_start_write(dict(self._state.start_values), target)

    def restore(self, params: RestoreStartSettingsParams) -> StartWriteResult:
        """Put back what the last write changed where a value still holds what that write stored or its original.

        A value that already holds the original counts as rolled back; any other value is reported as unclear.
        """
        rolled_back, unclear = [], []
        with self._lock:
            for key in reversed(params.keys):
                variable = self._variable(key)
                entry = self._written.get(variable.name)
                current = self._state.start_values.get(variable.name)
                if entry is None or current not in entry:
                    unclear.append(key)
                    continue
                self._set(variable.name, entry[0])
                # A second restore from an older apply must not roll back past this write.
                del self._written[variable.name]
                rolled_back.append(key)
        result = StartWriteResult(
            state=StartWriteState.UNCLEAR if unclear else StartWriteState.ROLLED_BACK,
            rolled_back=rolled_back,
            unclear=unclear,
        )
        if unclear:
            message = f"{len(unclear)} of {len(params.keys)} start values could not be restored"
            raise FunctionalError("external_change", message, data=result)
        return result

    def read(self, keys: list[str]) -> list[StartSettingReading]:
        with self._lock:
            return [self._read_one(key) for key in keys]

    def running(self, keys: list[str]) -> list[RunningSettingReading]:
        with self._lock:
            observed_at = datetime.now(UTC)
            readings = []
            for key in keys:
                variable = START_VARIABLE_BY_KEY.get(key)
                if variable is None or variable.observation == "none":
                    covers = None if variable is None else variable.covers or None
                    readings.append(RunningSettingReading(key=key, state="not_observable", covers=covers))
                    continue
                readings.append(
                    RunningSettingReading(
                        key=key,
                        state="known",
                        value=self._state.running[key],
                        started_at=self._state.running_started_at,
                        observed_at=observed_at,
                        source=variable.observation,
                        covers=variable.covers or None,
                    )
                )
            return readings

    def recreate(self) -> None:
        """A new container start: every stored value, or the DMS default where none is stored, becomes running."""
        with self._lock:
            running = default_running_values()
            for variable in MANAGED_START_VARIABLES.values():
                text = self._state.start_values.get(variable.name)
                if text is not None:
                    running[variable.logical_key] = variable.parse(text)
            self._state.running.update(running)
            self._state.running_started_at = datetime.now(UTC)

    def restart(self) -> None:
        """The mail server started again from the same container: the running values stay as they were."""
        with self._lock:
            self._state.running_started_at = datetime.now(UTC)

    def _variable(self, key: str):
        variable = START_VARIABLE_BY_KEY.get(key)
        if variable is None:
            message = f"{key} is not a managed start setting"
            raise FunctionalError("setting_not_managed", message)
        return variable

    def _targets(self, params: WriteStartSettingsParams) -> list[_Target]:
        targets = []
        for key in params.order:
            variable = self._variable(key)
            value = params.settings[key]
            try:
                [(_file, text)] = render_managed_values({key: RESET if isinstance(value, ResetMarker) else value})
            except StartValueError as error:
                raise FunctionalError("invalid_value", str(error)) from error
            targets.append(_Target(key, variable.name, text, params.expected_before[key]))
        return targets

    def _set(self, name: str, text: str | None) -> None:
        if text is None:
            self._state.start_values.pop(name, None)
        else:
            self._state.start_values[name] = text

    def _store(self, target: _Target) -> None:
        self._written[target.name] = (target.before, target.text)
        self._set(target.name, target.text)

    def _abort(self, targets: list[_Target], done: list[_Target], failing: _Target, error: Exception) -> TechnicalError:
        touched = [*done] if failing in done else [*done, failing]
        unclear = []
        for target in reversed(touched):
            if self._state.start_values.get(target.name) == target.text:
                self._set(target.name, target.before)
            if self._state.start_values.get(target.name) != target.before:
                unclear.append(target.key)
        rolled_back = [t.key for t in touched if t.key not in unclear and t in done]
        result = StartWriteResult(
            state=StartWriteState.UNCLEAR if unclear else StartWriteState.ROLLED_BACK,
            written=[t.key for t in done if t.text is not None],
            removed=[t.key for t in done if t.text is None],
            rolled_back=rolled_back,
            unclear=unclear,
        )
        message = f"{len(done)} of {len(targets)} start values were written, then the write failed: {error}"
        return TechnicalError("unexpected_response", message, data=result)

    def _read_one(self, key: str) -> StartSettingReading:
        variable = START_VARIABLE_BY_KEY.get(key) or FIXED_SERVICE_VARIABLES.get(key)
        if variable is None:
            return StartSettingReading(key=key, state="unknown", error="setting_not_managed")
        files = {**self._state.wizard_files, **self._state.start_values}
        return read_start_text(key, variable, files.get(variable.name))
