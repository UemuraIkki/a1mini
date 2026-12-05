"""Streaming planar XY trace runner with chunk pacing and immediate stop."""

from __future__ import annotations

from datetime import UTC, datetime
from math import hypot
from threading import Event, RLock, Thread
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from a1mini.config import Mode
from a1mini.gcode._motion import read_command
from a1mini.gcode.planar_trace import PlanarTracePlan
from a1mini.models import Model

if TYPE_CHECKING:
    from .manager import PrinterManager

TraceState = Literal["idle", "running", "completed", "cancelled", "failed"]
ACTIVE_PRINTER_PHASES = frozenset(
    {
        "PRINTING",
        "PREHEATING",
        "BED_LEVELING",
        "VIBRATION_CALIBRATION",
        "FLOW_CALIBRATION",
        "PAUSED",
    }
)


class TraceJobStatus(Model):
    job_id: str = ""
    state: TraceState = "idle"
    mode: Mode | None = None
    current_command: int = 0
    total_commands: int = 0
    progress_percent: float = 0.0
    current_x: float = 90.0
    current_y: float = 90.0
    stroke_count: int = 0
    total_distance_mm: float = 0.0
    estimated_duration_s: float = 0.0
    started_at: datetime | None = None
    finished_at: datetime | None = None
    message: str = ""


class MotionTraceRunner:
    """Runs one planar XY trajectory at a time without blocking FastAPI workers."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._cancel = Event()
        self._thread: Thread | None = None
        self._status = TraceJobStatus()

    def status(self) -> TraceJobStatus:
        with self._lock:
            return self._status.model_copy(deep=True)

    def start(self, manager: PrinterManager, plan: PlanarTracePlan) -> TraceJobStatus:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("A planar XY trace is already running")
            with manager.session() as (settings, client):
                printer_status = client.get_status()
                if printer_status.phase in ACTIVE_PRINTER_PHASES:
                    raise RuntimeError(
                        f"Printer is busy ({printer_status.phase}); "
                        "wait or stop the active job first"
                    )
                mode = settings.mode

            self._cancel.clear()
            initial_x, initial_y = (0.0, 0.0) if plan.home_xy else (90.0, 90.0)
            self._status = TraceJobStatus(
                job_id=uuid4().hex[:12],
                state="running",
                mode=mode,
                current_command=0,
                total_commands=plan.command_count,
                progress_percent=0.0,
                current_x=initial_x,
                current_y=initial_y,
                stroke_count=plan.stroke_count,
                total_distance_mm=plan.total_distance_mm,
                estimated_duration_s=plan.estimated_duration_s,
                started_at=datetime.now(UTC),
                finished_at=None,
                message="Streaming planar XY commands",
            )
            worker = Thread(
                target=self._run,
                args=(manager, plan, mode),
                name="a1mini-planar-trace",
                daemon=True,
            )
            self._thread = worker
            worker.start()
            return self._status.model_copy(deep=True)

    def stop(self, timeout: float = 2.0) -> TraceJobStatus:
        with self._lock:
            worker = self._thread
            self._cancel.set()
            if self._status.state == "running":
                self._status.state = "cancelled"
                self._status.finished_at = datetime.now(UTC)
                self._status.message = "Stopped by user"
        if worker is not None and worker.is_alive():
            worker.join(timeout=timeout)
        with self._lock:
            return self._status.model_copy(deep=True)

    def _sleep_cancelable(self, seconds: float) -> bool:
        if seconds <= 0.0:
            return self._cancel.is_set()
        return self._cancel.wait(seconds)

    def _run(self, manager: PrinterManager, plan: PlanarTracePlan, mode: Mode) -> None:
        commands = list(plan.commands)
        preamble: list[str] = []
        moves: list[str] = []
        trailing: list[str] = []

        for cmd in commands:
            op, _ = read_command(cmd)
            if op in {"G90", "G28"} and not moves:
                preamble.append(cmd)
            elif op == "M400":
                trailing.append(cmd)
            else:
                moves.append(cmd)

        cur_x, cur_y = (0.0, 0.0) if plan.home_xy else (90.0, 90.0)
        cur_feedrate_mm_s = 40.0
        sent_count = 0
        total = max(len(commands), 1)

        try:
            if preamble:
                with manager.command_lock, manager.session() as (_, client):
                    if self._cancel.is_set():
                        raise InterruptedError
                    client.send_gcode_lines(preamble)
                sent_count += len(preamble)
                with self._lock:
                    self._status.current_command = sent_count
                    self._status.progress_percent = round(sent_count * 100.0 / total, 1)
                if any(cmd.startswith("G28") for cmd in preamble):
                    wait_s = 2.5 if mode == "lan" else 0.15
                    if self._sleep_cancelable(wait_s):
                        raise InterruptedError

            chunk_size = 6
            for idx in range(0, len(moves), chunk_size):
                if self._cancel.is_set():
                    raise InterruptedError
                chunk = moves[idx : idx + chunk_size]
                chunk_duration_s = 0.0
                for cmd in chunk:
                    _, words = read_command(cmd)
                    if "F" in words and words["F"] > 0:
                        cur_feedrate_mm_s = words["F"] / 60.0
                    next_x = words.get("X", cur_x)
                    next_y = words.get("Y", cur_y)
                    chunk_duration_s += hypot(next_x - cur_x, next_y - cur_y) / max(
                        cur_feedrate_mm_s, 1.0
                    )
                    cur_x, cur_y = next_x, next_y

                with manager.command_lock, manager.session() as (_, client):
                    if self._cancel.is_set():
                        raise InterruptedError
                    client.send_gcode_lines(chunk)

                sent_count += len(chunk)
                with self._lock:
                    self._status.current_x = round(cur_x, 2)
                    self._status.current_y = round(cur_y, 2)
                    self._status.current_command = sent_count
                    self._status.progress_percent = round(sent_count * 100.0 / total, 1)

                pace_s = (
                    0.85 * chunk_duration_s if mode == "lan" else min(0.12, 0.25 * chunk_duration_s)
                )
                if self._sleep_cancelable(pace_s):
                    raise InterruptedError

            if trailing and not self._cancel.is_set():
                with manager.command_lock, manager.session() as (_, client):
                    if self._cancel.is_set():
                        raise InterruptedError
                    client.send_gcode_lines(trailing)
                sent_count += len(trailing)

            with self._lock:
                self._status.current_command = sent_count
                self._status.progress_percent = 100.0
                self._status.state = "completed"
                self._status.finished_at = datetime.now(UTC)
                self._status.message = "Planar XY trace finished"
        except InterruptedError:
            with self._lock:
                if self._status.state == "running":
                    self._status.state = "cancelled"
                    self._status.finished_at = datetime.now(UTC)
                    self._status.message = "Stopped by user"
        except Exception:
            with self._lock:
                self._status.state = "failed"
                self._status.finished_at = datetime.now(UTC)
                self._status.message = "Failed to send planar XY trace commands"
