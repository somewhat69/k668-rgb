"""
Macro recorder, timeline editor, persistence store, and playback scheduler for Redragon K668.

Supports:
- Timeline steps: key_down, key_up, key_tap, mouse_click, mouse_down, mouse_up,
  mouse_scroll, delay (ms), text (Unicode string), command (app/URL)
- Play modes: 'once', 'loop' (N repeats), 'while_held' (repeat until release), 'toggle' (on/off)
- Trigger binding by key id + optional modifier list + optional foreground app regex/substring filter
  + optional trigger key suppression (e.g. for M1..M4 remapped to F13..F16)
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
import json
from pathlib import Path
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set
import uuid

from .hid_transport import get_config_dir
from .input_hooks import InputSender, get_active_app_info


PLAY_MODES = ("once", "loop", "while_held", "toggle")


@dataclass
class MacroStep:
    """Single timeline action inside a macro."""

    type: str                    # key_down, key_up, key_tap, mouse_click, mouse_down, mouse_up, mouse_scroll, delay, text, command
    key: str = ""                # e.g. 'Ctrl+C', 'f5', 'lshift', 'a'
    button: str = "left"         # left, right, middle, back, forward
    text: str = ""
    command: str = ""
    ms: int = 25                 # delay in ms or scroll delta

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MacroStep":
        return cls(
            type=str(data.get("type", "delay")),
            key=str(data.get("key", "")),
            button=str(data.get("button", "left")),
            text=str(data.get("text", "")),
            command=str(data.get("command", "")),
            ms=max(0, int(data.get("ms", 25))),
        )


@dataclass
class MacroDef:
    """Complete named macro with trigger & execution policy."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    name: str = "New Macro"
    enabled: bool = True
    trigger_key: str = "f13"         # e.g. 'f13' (M1 after 1-click HW remap)
    trigger_modifiers: List[str] = field(default_factory=list)  # ['ctrl', 'shift']
    app_filter: str = ""             # substring/pipe filter e.g. 'code|chrome'
    play_mode: str = "once"          # once, loop, while_held, toggle
    loop_count: int = 1
    suppress_trigger: bool = True
    steps: List[MacroStep] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["steps"] = [s.to_dict() for s in self.steps]
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MacroDef":
        mode = str(data.get("play_mode", "once"))
        if mode not in PLAY_MODES:
            mode = "once"
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:8]),
            name=str(data.get("name") or "Macro"),
            enabled=bool(data.get("enabled", True)),
            trigger_key=str(data.get("trigger_key", "")).strip().lower(),
            trigger_modifiers=[str(m).strip().lower() for m in data.get("trigger_modifiers", []) if str(m).strip()],
            app_filter=str(data.get("app_filter", "")).strip(),
            play_mode=mode,
            loop_count=max(1, int(data.get("loop_count", 1))),
            suppress_trigger=bool(data.get("suppress_trigger", True)),
            steps=[MacroStep.from_dict(s) for s in data.get("steps", [])],
        )


def default_macros() -> List[MacroDef]:
    """Provide clean starter examples (disabled by default except safe M1..M4 templates if enabled by user)."""
    return [
        MacroDef(
            id="m1_copy_paste_example",
            name="M1 Quick Terminal Clear & Status (Example)",
            enabled=False,
            trigger_key="f13",
            play_mode="once",
            suppress_trigger=True,
            steps=[
                MacroStep(type="text", text="git status"),
                MacroStep(type="delay", ms=30),
                MacroStep(type="key_tap", key="enter"),
            ],
        ),
        MacroDef(
            id="m2_snippet_example",
            name="M2 Signature Snippet (Example)",
            enabled=False,
            trigger_key="f14",
            play_mode="once",
            suppress_trigger=True,
            steps=[
                MacroStep(type="text", text="Best regards,"),
                MacroStep(type="key_tap", key="enter"),
            ],
        ),
    ]


class _ActiveExecution:
    def __init__(self, macro_id: str) -> None:
        self.macro_id = macro_id
        self.stop_evt = threading.Event()
        self.held_keys: List[str] = []
        self.held_mouse: List[str] = []
        self.thread: Optional[threading.Thread] = None


class MacroEngine:
    """Thread-safe macro storage, live recorder, and non-blocking execution engine."""

    def __init__(
        self,
        sender: Optional[InputSender] = None,
        store_path: Optional[Path] = None,
        app_provider: Optional[Callable[[], str]] = None,
    ) -> None:
        self.sender = sender or InputSender()
        self.store_path = store_path or (get_config_dir() / "macros.json")
        self._app_provider = app_provider or get_active_app_info
        self._lock = threading.RLock()
        self.macros: Dict[str, MacroDef] = {}
        self._running: Dict[str, _ActiveExecution] = {}
        self._held_triggers: Set[str] = set()
        self._suppressed_keys: Set[str] = set()
        self._last_trigger_ts: Dict[str, float] = {}
        self.layer2_enabled: bool = True
        self.layer2_trigger: str = "f24"

        # Recorder state
        self._recording = False
        self._record_include_mouse = False
        self._recorded_steps: List[MacroStep] = []
        self._last_record_time: float = 0.0
        self._record_stop_key: str = "esc"

        # Telemetry log
        self.execution_log: List[Dict[str, Any]] = []
        self.load()

    def load(self) -> None:
        with self._lock:
            self.macros.clear()
            if self.store_path.exists():
                try:
                    raw = json.loads(self.store_path.read_text(encoding="utf-8"))
                    self.layer2_enabled = bool(raw.get("layer2_enabled", True))
                    self.layer2_trigger = str(raw.get("layer2_trigger", "f24")).strip().lower()
                    for item in raw.get("macros", []):
                        m = MacroDef.from_dict(item)
                        self.macros[m.id] = m
                    return
                except Exception:
                    pass
            for m in default_macros():
                self.macros[m.id] = m

    def save(self) -> None:
        with self._lock:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            doc = {
                "schema": 1,
                "layer2_enabled": self.layer2_enabled,
                "layer2_trigger": self.layer2_trigger,
                "macros": [m.to_dict() for m in self.macros.values()],
            }
            self.store_path.write_text(json.dumps(doc, indent=2), encoding="utf-8")

    def list_macros(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [m.to_dict() for m in self.macros.values()]

    def upsert_macro(self, data: Dict[str, Any]) -> MacroDef:
        m = MacroDef.from_dict(data)
        with self._lock:
            self.macros[m.id] = m
            self.save()
        return m

    def delete_macro(self, macro_id: str) -> bool:
        self.stop_macro(macro_id)
        with self._lock:
            removed = self.macros.pop(macro_id, None) is not None
            if removed:
                self.save()
            return removed

    # --- Live Macro Recording ---

    def start_recording(self, *, include_mouse: bool = False, stop_key: str = "esc") -> None:
        with self._lock:
            self._recording = True
            self._record_include_mouse = include_mouse
            self._recorded_steps = []
            self._last_record_time = time.monotonic()
            self._record_stop_key = stop_key.lower()

    def stop_recording(self) -> List[Dict[str, Any]]:
        with self._lock:
            self._recording = False
            steps = [s.to_dict() for s in self._recorded_steps]
            return steps

    def is_recording(self) -> bool:
        with self._lock:
            return self._recording

    def get_recording_state(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "recording": self._recording,
                "include_mouse": self._record_include_mouse,
                "stop_key": self._record_stop_key,
                "steps": [s.to_dict() for s in self._recorded_steps],
            }

    def _append_recorded_delay(self, now: float) -> None:
        delta_ms = int((now - self._last_record_time) * 1000)
        self._last_record_time = now
        if self._recorded_steps and delta_ms >= 5:
            self._recorded_steps.append(MacroStep(type="delay", ms=min(delta_ms, 15000)))

    # --- Hook Event Handler ---

    def handle_input_event(
        self,
        ev_type: str,
        target_id: str,
        is_down: bool,
        active_mods: Set[str],
    ) -> bool:
        """
        Process a global hook event for macro recording and trigger playback.
        Returns True ONLY if the key event should be suppressed from the OS.
        """
        now = time.monotonic()

        with self._lock:
            if self._recording:
                if ev_type == "key":
                    if is_down and target_id == self._record_stop_key:
                        self._recording = False
                        return True
                    self._append_recorded_delay(now)
                    self._recorded_steps.append(
                        MacroStep(type="key_down" if is_down else "key_up", key=target_id)
                    )
                elif ev_type == "mouse" and self._record_include_mouse:
                    self._append_recorded_delay(now)
                    self._recorded_steps.append(
                        MacroStep(type="mouse_down" if is_down else "mouse_up", button=target_id)
                    )
                return False

            if ev_type != "key":
                return False

            if self.layer2_enabled and self.layer2_trigger and target_id == self.layer2_trigger:
                return True

            # Match enabled macros bound to target_id
            candidates = [
                m for m in self.macros.values()
                if m.enabled and m.trigger_key == target_id
            ]

        if not candidates:
            return False

        # Handle keyup stop cleanly, only suppressing if keydown was suppressed
        if not is_down:
            with self._lock:
                self._held_triggers.discard(target_id)
                was_suppressed = target_id in self._suppressed_keys
                self._suppressed_keys.discard(target_id)
            for m in candidates:
                if m.play_mode == "while_held" and self.is_macro_running(m.id):
                    self.stop_macro(m.id)
            return was_suppressed

        # Ignore OS key auto-repeat while trigger key remains held down
        with self._lock:
            if target_id in self._held_triggers:
                return target_id in self._suppressed_keys
            self._held_triggers.add(target_id)

        # Debounce key auto-repeat on keydown
        app_name: Optional[str] = None
        suppress_any = False
        for m in candidates:
            req_mods = set(m.trigger_modifiers)
            if req_mods and not req_mods.issubset(active_mods):
                continue
            if m.app_filter:
                if app_name is None:
                    app_name = self._app_provider().lower()
                tokens = [tok.strip().lower() for tok in m.app_filter.split("|") if tok.strip()]
                if not any(tok in app_name for tok in tokens):
                    continue

            if m.suppress_trigger:
                suppress_any = True

            # Trigger execution / toggle / while_held guard
            with self._lock:
                already_running = m.id in self._running
                if m.play_mode == "toggle":
                    if already_running:
                        self.stop_macro(m.id)
                    else:
                        self.run_macro(m.id)
                elif m.play_mode == "while_held":
                    if not already_running:
                        self.run_macro(m.id)
                else:
                    last = self._last_trigger_ts.get(m.id, 0.0)
                    if (now - last) >= 0.06 and not already_running:
                        self._last_trigger_ts[m.id] = now
                        self.run_macro(m.id)

        if suppress_any:
            with self._lock:
                self._suppressed_keys.add(target_id)
        return suppress_any

    # --- Playback Execution ---

    def is_macro_running(self, macro_id: str) -> bool:
        with self._lock:
            act = self._running.get(macro_id)
            return act is not None and not act.stop_evt.is_set()

    def run_macro(self, macro_id: str) -> bool:
        with self._lock:
            macro = self.macros.get(macro_id)
            if macro is None:
                return False
            self.stop_macro(macro_id)
            ctx = _ActiveExecution(macro_id)
            t = threading.Thread(
                target=self._execute_worker,
                args=(macro, ctx),
                name=f"k668-macro-{macro_id}",
                daemon=True,
            )
            ctx.thread = t
            self._running[macro_id] = ctx
            self._append_log(f"Started macro '{macro.name}' ({macro.play_mode})")
            t.start()
            return True

    def stop_macro(self, macro_id: str) -> None:
        with self._lock:
            ctx = self._running.pop(macro_id, None)
        if ctx is not None:
            ctx.stop_evt.set()

    def stop_all(self) -> None:
        with self._lock:
            ctxs = list(self._running.values())
            self._running.clear()
        for ctx in ctxs:
            ctx.stop_evt.set()
        for ctx in ctxs:
            if ctx.thread is not None and ctx.thread.is_alive() and threading.current_thread() is not ctx.thread:
                ctx.thread.join(timeout=0.5)

    def _append_log(self, msg: str) -> None:
        with self._lock:
            self.execution_log.append({"ts": time.strftime("%H:%M:%S"), "msg": msg})
            if len(self.execution_log) > 60:
                self.execution_log = self.execution_log[-60:]

    def _execute_worker(self, macro: MacroDef, ctx: _ActiveExecution) -> None:
        try:
            iterations = 1
            infinite = False
            if macro.play_mode == "loop":
                iterations = max(1, macro.loop_count)
            elif macro.play_mode in ("while_held", "toggle"):
                infinite = True

            count = 0
            while not ctx.stop_evt.is_set() and (infinite or count < iterations):
                count += 1
                for step in macro.steps:
                    if ctx.stop_evt.is_set():
                        break
                    self._exec_step(step, ctx)
                if (infinite or count < iterations) and not ctx.stop_evt.is_set():
                    ctx.stop_evt.wait(0.015)
        except Exception as exc:
            self._append_log(f"Macro '{macro.name}' error: {exc}")
        finally:
            # Safety cleanup: release any key/button held down by this macro
            for k in reversed(ctx.held_keys):
                try:
                    self.sender.send_key(k, False)
                except Exception:
                    pass
            for b in reversed(ctx.held_mouse):
                try:
                    self.sender.send_mouse_button(b, False)
                except Exception:
                    pass
            with self._lock:
                if self._running.get(macro.id) is ctx:
                    self._running.pop(macro.id, None)

    def _exec_step(self, step: MacroStep, ctx: _ActiveExecution) -> None:
        st = step.type
        if st == "delay":
            if step.ms > 0:
                ctx.stop_evt.wait(step.ms / 1000.0)
        elif st == "key_down":
            if step.key:
                self.sender.send_key(step.key, True)
                ctx.held_keys.append(step.key)
        elif st == "key_up":
            if step.key:
                self.sender.send_key(step.key, False)
                if step.key in ctx.held_keys:
                    ctx.held_keys.remove(step.key)
        elif st == "key_tap":
            if step.key:
                self.sender.send_key_combo(step.key)
        elif st == "mouse_down":
            self.sender.send_mouse_button(step.button, True)
            ctx.held_mouse.append(step.button)
        elif st == "mouse_up":
            self.sender.send_mouse_button(step.button, False)
            if step.button in ctx.held_mouse:
                ctx.held_mouse.remove(step.button)
        elif st == "mouse_click":
            self.sender.send_mouse_button(step.button, True)
            ctx.stop_evt.wait(0.015)
            self.sender.send_mouse_button(step.button, False)
        elif st == "mouse_scroll":
            self.sender.send_mouse_scroll(step.ms or 1)
        elif st == "text":
            self.sender.send_text(step.text)
        elif st == "command":
            self.sender.run_command(step.command)
