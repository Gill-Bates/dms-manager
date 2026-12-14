#!/usr/bin/env python3
#
# app/adapters/simulated_start.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The start-settings operations of the simulated adapter over its in-memory value files.

It follows the DMS 17 adapter's contract and validators, so a test sees the same results, but nothing here is
evidence of DMS behaviour. A write behaves like the executor: the value is applied and the running state shows it.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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
from app.adapters.v17.start_operations import (
    START_VARIABLE_BY_KEY,
    plan_start_write,
    read_start_text,
    render_start_value,
    start_variable,
)
from app.adapters.v17.start_set import (
    FIXED_SERVICE_VARIABLES,
    MANAGED_START_VARIABLES,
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
        # Called with the Logical_Key after each value file of a write changed; a test may fail here.
        self.after_file_written: Callable[[str], None] | None = None
        self._written: dict[str, tuple[str | None, str | None]] = {}
        # A test sets this to make the running-state read fail like an executor that cannot be asked.
        self.fail_running = False
        # The service restarts after a write; its start time is taken at the next observation, after the write.
        self._restarted = False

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
            running_before = {t.key: self._state.running[t.key] for t in targets}
            done: list[_Target] = []
            for target in targets:
                try:
                    self._store(target)
                    self._apply_running(target)
                    done.append(target)
                    if self.after_file_written is not None:
                        self.after_file_written(target.key)
                except Exception as error:
                    raise self._abort(targets, done, target, error, running_before) from error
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
                variable = start_variable(key)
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
        if self.fail_running:
            message = "the running state cannot be read"
            raise OSError(message)
        with self._lock:
            if self._restarted:
                self._restarted = False
                self._state.running_started_at = datetime.now(UTC)
            # A reading strictly after the start, even when both fall into one clock tick.
            observed_at = max(datetime.now(UTC), self._state.running_started_at + timedelta(microseconds=1))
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

    def _apply_running(self, target: _Target) -> None:
        variable = start_variable(target.key)
        defaults = default_running_values()
        self._state.running[target.key] = defaults[target.key] if target.text is None else variable.parse(target.text)
        self._restarted = True

    def _targets(self, params: WriteStartSettingsParams) -> list[_Target]:
        targets = []
        for key in params.order:
            variable = start_variable(key)
            _file, text = render_start_value(key, params.settings[key])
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

    def _abort(
        self,
        targets: list[_Target],
        done: list[_Target],
        failing: _Target,
        error: Exception,
        running_before: Mapping[str, SettingScalar],
    ) -> TechnicalError:
        touched = [*done] if failing in done else [*done, failing]
        unclear = []
        for target in reversed(touched):
            if self._state.start_values.get(target.name) == target.text:
                self._set(target.name, target.before)
            if self._state.start_values.get(target.name) != target.before:
                unclear.append(target.key)
            else:
                self._state.running[target.key] = running_before[target.key]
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
