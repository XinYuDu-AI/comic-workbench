"""Native full-page production pipeline with frozen snapshots and crash recovery."""

from __future__ import annotations

import concurrent.futures
import json
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, NoReturn

from . import backend as bk
from . import db as dbm
from . import models, prompts, text_check

AUTO_REPAIR_BUDGET = 2
_DETAIL_CATS = frozenset({"policy_violation", "protocol", "runtime", "timeout", "image_limit", "invalid_output"})
_THINKING_MSG = {"image": "正在构思画面与分格布局…", "text_read": "正在逐处盲读画面文字…", "review": "正在对照分镜执行 5 维视觉复核…"}


def _exc_detail(exc: Exception) -> tuple[str, str]:
    if not isinstance(exc, bk.ExecutionError):
        return "", ""
    cat, blocked = str(exc.category or ""), " ".join(x for x in (exc.blocked_tool, exc.blocked_summary) if x)
    return ("\n".join(p for p in (f"错误类型：{cat}" if cat else "", f"拦截详情：{blocked}" if blocked else "") if p)[:1000] if (blocked or cat in _DETAIL_CATS) else ""), cat


def _page_err_msg(pk: str, exc: Exception) -> str:
    return f"页面 {pk} 绘制失败：{str(exc).strip()[:300] or ('该页已停止' if isinstance(exc, InterruptedError) else '该页绘制失败')}"


def _bad(msg: str) -> NoReturn:
    raise ValueError(msg)


def _jload(raw: str | None) -> Any:
    with suppress(TypeError, ValueError):
        return json.loads(raw) if raw else None
    return None


def _parse_ps(raw_json: str | None) -> dict[str, Any]:
    base = {**models.DEFAULT_PROJECT_SETTINGS, "publication_counts": dict(models.DEFAULT_PROJECT_SETTINGS["publication_counts"])}
    if not isinstance(parsed := _jload(raw_json), dict):
        return base
    out = {**base, **{k: v for k, v in parsed.items() if k in base and k != "publication_counts"}}
    if isinstance(c := parsed.get("publication_counts"), dict):
        out["publication_counts"] = {k: c[k] if type(c.get(k)) is int and 1 <= c[k] <= 6 else base["publication_counts"][k] for k in ("titles", "bodies", "hashtags")}
    return out


def _cand(row: dict[str, Any]) -> dict[str, Any]:
    return {**{k: row[k] for k in ("id", "work_id", "page_key", "job_id", "manuscript_sha256", "prompt_sha256", "image_path", "image_sha256", "status", "created_at")}, "storyboard_rev": int(row["storyboard_rev"]), "text_check": _jload(row["text_check_json"]), "review": _jload(row["review_json"])}


def _job(row: dict[str, Any], pending: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    out = {**{k: row[k] for k in ("id", "work_id", "kind", "status", "request_id", "error", "created_at", "updated_at")}, "snapshot": _jload(row["snapshot_json"]) or {}}
    return {**out, "pending_interactions": pending} if pending is not None else out


class ProductionPipeline:
    """Orchestrate native drawing, blind text check, review, revision, and crash recovery."""

    def __init__(self, db: dbm.Database, backend: bk.ExecutionBackend, emit: Callable[[str, dict[str, Any]], None] | None = None) -> None:
        self.db, self.backend, self._lock = db, backend, threading.RLock()
        self._slot_cond, self._running_page_slots = threading.Condition(self._lock), 0
        self._emit: Callable[[str, dict[str, Any]], None] = emit or (lambda _ev, _pl: None)
        self._active_jobs: dict[str, dict[str, Any]] = {}
        self._busy_pages: dict[tuple[str, str], dict[str, Any]] = {}
        self._active_tasks: dict[str, set[str]] = {}
        self._cancel_requested: set[str] = set()
        self._pending: dict[str, dict[str, dict[str, Any]]] = {}
        self.recover_interrupted()

    def set_emitter(self, emit: Callable[[str, dict[str, Any]], None] | None) -> None:
        self._emit = emit or (lambda _ev, _pl: None)

    def _current_concurrency(self, settings: dict[str, Any] | None = None) -> int:
        raw = (settings if settings is not None else self.db.get_settings()).get("draw_concurrency", 3)
        return max(1, min(4, raw)) if type(raw) is int else 3

    def recover_interrupted(self) -> dict[str, int]:
        ts = dbm.now_iso()
        with self.db.transaction():
            nj = self.db.execute("UPDATE jobs SET status='interrupted', error=CASE WHEN error='' THEN '上次任务意外中断，已保存的候选已保留。' ELSE error END, updated_at=? WHERE status IN ('queued','running')", (ts,)).rowcount
            ni = self.db.execute("UPDATE calls SET status='uncertain', uncertain=1, error=CASE WHEN error='' THEN '进程中断，绘图结果尚未确认。' ELSE error END, finished_at=? WHERE status='pending' AND stage='image'", (ts,)).rowcount
            no = self.db.execute("UPDATE calls SET status='failed', error=CASE WHEN error='' THEN '进程中断，该步骤未完成。' ELSE error END, finished_at=? WHERE status='pending' AND stage!='image'", (ts,)).rowcount
        return {"jobs": nj, "calls": ni + no}

    def is_busy(self) -> bool:
        with self._lock:
            return bool(self._active_jobs)

    def pending_interactions(self, job_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return [{"request_id": rid, "interaction": e["interaction"]} for rid, e in self._pending.get(job_id, {}).items()]

    def active_jobs(self, work_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            jids = [jid for jid, info in self._active_jobs.items() if work_id is None or info["work_id"] == work_id]
        if not jids:
            return []
        rows = self.db.query_all(f"SELECT * FROM jobs WHERE id IN ({','.join('?' * len(jids))}) ORDER BY created_at ASC, rowid ASC", tuple(jids))
        return [_job(r, self.pending_interactions(r["id"])) for r in rows]

    def active_job(self, work_id: str | None = None) -> dict[str, Any] | None:
        return jobs[0] if (jobs := self.active_jobs(work_id)) else None

    def busy_pages(self, work_id: str) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {pk: {"job_id": p["job_id"], "kind": info["kind"], "status": p["status"], "stage": p["stage"], "message": p["message"]} for (wid, pk), p in self._busy_pages.items() if wid == work_id and (info := self._active_jobs.get(p["job_id"])) is not None}

    def _release_page(self, job_id: str, work_id: str, page_key: str) -> None:
        with self._slot_cond:
            if (p := self._busy_pages.get((work_id, page_key))) is not None and p["job_id"] == job_id:
                self._busy_pages.pop((work_id, page_key), None)

    def _set_page_progress(self, job_id: str, work_id: str, page_key: str, stage: str, phase: str, message: str, *,
                           detail: str = "", warning: bool = False, extra: dict[str, Any] | None = None) -> None:
        with self._lock:
            if (p := self._busy_pages.get((work_id, page_key))) is not None and p["job_id"] == job_id:
                p["stage"], p["message"] = stage, (message or p["message"])
        pl: dict[str, Any] = {"job_id": job_id, "work_id": work_id, "page_key": page_key, "stage": stage, "phase": phase, "message": message} | ({"detail": detail} if detail else {}) | ({"warning": True} if warning else {}) | dict(extra or {})
        self._emit("job.progress", pl)

    def get_job(self, job_id: str) -> dict[str, Any]:
        if (row := self.db.query_one("SELECT * FROM jobs WHERE id=?", (job_id,))) is None:
            raise dbm.NotFoundError(f"找不到任务：{job_id}")
        return _job(row, self.pending_interactions(job_id))

    def wait_active(self, timeout: float = 10.0) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            with self._slot_cond:
                if not self._active_jobs:
                    return True
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False
                threads = [t for info in self._active_jobs.values() if (t := info.get("thread")) is not None and t.is_alive()]
                if not threads:
                    self._slot_cond.wait(timeout=min(0.05, rem))
                    continue
            threads[0].join(timeout=max(0.0, deadline - time.monotonic()))

    def page_call_stats(self, work_id: str) -> dict[str, dict[str, Any]]:
        rows = self.db.query_all("SELECT page_key, COALESCE(SUM(image_attempts),0) AS a, MAX(uncertain) AS u FROM calls WHERE work_id=? AND stage='image' GROUP BY page_key", (work_id,))
        return {r["page_key"]: {"image_attempts": int(r["a"]), "has_uncertain": bool(r["u"])} for r in rows}

    def _require_work(self, work_id: str) -> dict[str, Any]:
        if (row := self.db.query_one("SELECT * FROM works WHERE id=? AND deleted_at IS NULL", (work_id,))) is None:
            raise dbm.NotFoundError(f"找不到作品：{work_id}")
        return row

    def _require_cand(self, work_id: str, candidate_id: str, page_key: str | None = None) -> tuple[dict[str, Any], Path]:
        sql = "SELECT * FROM candidates WHERE id=? AND work_id=?" + (" AND page_key=?" if page_key else "")
        if (row := self.db.query_one(sql, (candidate_id, work_id, page_key) if page_key else (candidate_id, work_id))) is None:
            raise dbm.NotFoundError(f"找不到候选图：{candidate_id}")
        if not (path := self.db.safe_path(row["image_path"])).is_file():
            raise dbm.NotFoundError(f"候选图文件不存在：{candidate_id}")
        if models.sha256_bytes(path.read_bytes()) != row["image_sha256"]:
            _bad("候选图文件校验失败。")
        return _cand(row), path

    def _find_idem(self, work_id: str, req_id: str) -> dict[str, Any] | None:
        if not req_id or (row := self.db.query_one("SELECT * FROM jobs WHERE work_id=? AND request_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (work_id, req_id))) is None:
            return None
        return _job(row, self.pending_interactions(row["id"]))

    def _prepare(self, work_id: str, request_id: str, page_key: str | None = None) -> tuple[dict[str, Any] | None, dict[str, Any], int, dict[str, Any], str, str]:
        req_id, work = (request_id or "").strip(), self._require_work(work_id)
        rev = int(work["active_storyboard_rev"])
        if rev <= 0 or (sb := self.db.query_one("SELECT * FROM storyboards WHERE work_id=? AND revision=?", (work_id, rev))) is None:
            _bad("当前作品还没有分镜，请先生成或保存分镜。")
        spec = json.loads(sb["spec_json"])
        if existing := self._find_idem(work_id, req_id):
            return existing, work, rev, spec, sb["content_sha256"], req_id
        if page_key is not None and page_key not in [p["page_key"] for p in spec["pages"]]:
            _bad(f"分镜中找不到页面「{page_key}」。")
        return None, work, rev, spec, sb["content_sha256"], req_id

    def _freeze_snapshot(self, job_id: str, work: dict[str, Any], sb_rev: int, spec: dict[str, Any], sb_sha: str, *,
                         copy_refs: bool = True, source_copy: tuple[str, Path] | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        app_s, ps, ref_rows, frozen_refs, merged_extra = self.db.get_settings(), None, [], [], dict(extra or {})
        if work["project_id"] and (proj := self.db.query_one("SELECT settings_json FROM projects WHERE id=? AND deleted_at IS NULL", (work["project_id"],))):
            ps = _parse_ps(proj["settings_json"])
            ref_rows.extend(self.db.query_all("SELECT * FROM reference_images WHERE owner_type='project' AND owner_id=? ORDER BY created_at ASC, id ASC", (work["project_id"],)))
        ref_rows.extend(self.db.query_all("SELECT * FROM reference_images WHERE owner_type='work' AND owner_id=? ORDER BY created_at ASC, id ASC", (work["id"],)))
        if source_copy is not None:
            src_rel = f"works/{work['id']}/jobs/{job_id}/references/00_source_{source_copy[0]}.png"
            dbm.atomic_write_bytes(self.db.safe_path(src_rel), source_copy[1].read_bytes())
            merged_extra["source_rel_path"] = src_rel
        if copy_refs:
            for idx, ref in enumerate(ref_rows, 1):
                src = self.db.safe_path(ref["rel_path"])
                if not src.is_file() or models.sha256_bytes(raw := src.read_bytes()) != ref["sha256"]:
                    _bad(f"参考图「{ref['name']}」文件缺失或校验失败。")
                rel = f"works/{work['id']}/jobs/{job_id}/references/{idx:02d}_{ref['id']}.png"
                dbm.atomic_write_bytes(self.db.safe_path(rel), raw)
                frozen_refs.append({**{k: ref[k] for k in ("id", "name", "use_mode", "sha256")}, "frozen_rel_path": rel})
        return {
            "storyboard_rev": sb_rev, "storyboard_sha256": sb_sha, "spec": spec, "project_settings": ps, "references": frozen_refs,
            "settings": {k: app_s[k] for k in ("model", "reasoning_effort", "system_prompt", "personal_prompt")} | {"enable_visual_review": bool(app_s["enable_visual_review"]), "enable_auto_repair": bool(app_s["enable_auto_repair"]), "draw_concurrency": self._current_concurrency(app_s)},
            **merged_extra,
        }

    def _is_cancelled(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._cancel_requested

    @contextmanager
    def _page_slot(self, job_id: str, work_id: str, page_key: str) -> Iterator[None]:
        waited = False
        while True:
            emit_ev = db_to = None
            with self._slot_cond:
                if job_id in self._cancel_requested:
                    raise InterruptedError()
                info, pinfo = self._active_jobs.get(job_id), self._busy_pages.get((work_id, page_key))
                if acquired := (self._running_page_slots < self._current_concurrency()):
                    self._running_page_slots += 1
                    was_q = waited or (info is not None and info.get("status") == "queued") or (pinfo is not None and pinfo.get("status") == "queued")
                    if info is not None:
                        info["running_slots"], info["status"] = int(info.get("running_slots", 0)) + 1, "running"
                    if pinfo is not None and pinfo["job_id"] == job_id:
                        pinfo.update({"status": "running", **({"stage": "queue", "message": "已获得并发空位，开始处理…"} if was_q else {})})
                    if was_q:
                        db_to, emit_ev = ("running", "queued"), ("running", "已获得并发空位，开始处理…")
                elif not waited:
                    waited = True
                    if info is not None and int(info.get("running_slots", 0)) == 0:
                        info["status"], db_to = "queued", ("queued", "running")
                    if pinfo is not None and pinfo["job_id"] == job_id:
                        pinfo["status"], pinfo["stage"], pinfo["message"] = "queued", "queue", "排队等待并行空位…"
                    emit_ev = ("queued", "排队等待并行空位…")
                elif self._running_page_slots >= self._current_concurrency():
                    self._slot_cond.wait(timeout=0.25)
            if db_to:
                with self.db.transaction():
                    self.db.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=? AND status=?", (db_to[0], dbm.now_iso(), job_id, db_to[1]))
            if emit_ev:
                self._emit("job.progress", {"job_id": job_id, "work_id": work_id, "page_key": page_key, "stage": "queue", "phase": emit_ev[0], "message": emit_ev[1]})
            if acquired:
                break
        try:
            yield
        finally:
            with self._slot_cond:
                self._running_page_slots = max(0, self._running_page_slots - 1)
                if (info := self._active_jobs.get(job_id)) is not None:
                    info["running_slots"] = max(0, int(info.get("running_slots", 0)) - 1)
                self._slot_cond.notify_all()

    def _submit_job(self, work: dict[str, Any], sb_rev: int, spec: dict[str, Any], sb_sha: str, kind: str, req_id: str,
                    worker: Callable[[str, dict[str, Any]], str], *, sync: bool, copy_refs: bool = True,
                    source_copy: tuple[str, Path] | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        work_id, jid, ts = work["id"], dbm.new_id(), dbm.now_iso()
        target_pages = list((extra or {}).get("page_keys") or ())
        with self._slot_cond:
            if existing := self._find_idem(work_id, req_id):
                return existing
            if conflicts := [pk for pk in target_pages if (work_id, pk) in self._busy_pages]:
                raise dbm.ConflictError(f"页面 {'、'.join(conflicts)} 当前已有任务正在进行，请等待完成或先停止该页。")
            snap = self._freeze_snapshot(jid, work, sb_rev, spec, sb_sha, copy_refs=copy_refs, source_copy=source_copy, extra=extra)
            init_status = "queued" if (not sync and self._running_page_slots >= self._current_concurrency()) else "running"
            with self.db.transaction():
                self.db.execute("INSERT INTO jobs(id, work_id, kind, status, request_id, snapshot_json, error, created_at, updated_at) VALUES(?,?,?,?,?,?,'',?,?)",
                                (jid, work_id, kind, init_status, req_id, json.dumps(snap, ensure_ascii=False), ts, ts))
            self._active_jobs[jid] = {"work_id": work_id, "page_keys": tuple(target_pages), "kind": kind, "status": init_status, "thread": None, "running_slots": 0, "page_errors": {}}
            for pk in target_pages:
                self._busy_pages[(work_id, pk)] = {"job_id": jid, "status": init_status, "stage": kind, "message": ""}
        self._emit("job.started", {"job_id": jid, "work_id": work_id, "kind": kind, "page_keys": target_pages, "status": init_status})

        def runner() -> None:
            t0 = time.monotonic()
            pks = ",".join(snap.get("page_keys") or ()) or "-"
            conc = int(snap.get("settings", {}).get("draw_concurrency", 3)) if kind == "draw" else 1
            with suppress(OSError):
                print(f"[{dbm.now_iso()}] job={jid[:8]} event=start kind={kind} pages={pks} concurrency={conc}", file=sys.stderr, flush=True)
            status, err, err_detail, err_category = "failed", "", "", ""
            try:
                err = worker(jid, snap) or ""
                status = "cancelled" if self._is_cancelled(jid) else "completed"
            except InterruptedError:
                status, err = "cancelled", "任务已停止，已保存的候选已保留。"
            except Exception as exc:  # noqa: BLE001
                status, err = ("cancelled" if self._is_cancelled(jid) else "failed"), str(exc)[:1000]
                if status == "failed":
                    err_detail, err_category = _exc_detail(exc)
            finally:
                with self.db.transaction():
                    self.db.execute("UPDATE jobs SET status=?, error=?, updated_at=? WHERE id=?", (status, err, dbm.now_iso(), jid))
                with self._slot_cond:
                    page_errs = dict((self._active_jobs.pop(jid, None) or {}).get("page_errors") or {})
                    for pk in target_pages:
                        self._release_page(jid, work_id, pk)
                    self._active_tasks.pop(jid, None)
                    self._cancel_requested.discard(jid)
                    self._pending.pop(jid, None)
                    self._slot_cond.notify_all()
                with suppress(OSError):
                    print(f"[{dbm.now_iso()}] job={jid[:8]} event=finish kind={kind} pages={pks} concurrency={conc} status={status} elapsed={time.monotonic() - t0:.2f}s", file=sys.stderr, flush=True)
                self._emit("job.finished", {"job_id": jid, "work_id": work_id, "job": self.get_job(jid), "error_detail": err_detail, "error_category": err_category, "page_errors": page_errs})

        if sync:
            runner()
            return self.get_job(jid)
        t = threading.Thread(target=runner, name=f"job-{jid[:8]}", daemon=True)
        with self._slot_cond:
            if jid in self._active_jobs:
                self._active_jobs[jid]["thread"] = t
        t.start()
        return self.get_job(jid)

    def _finish_call(self, call_id: str, status: str, attempts: int, uncertain: bool, err: str) -> None:
        with self.db.transaction():
            self.db.execute("UPDATE calls SET status=?, image_attempts=?, uncertain=?, error=?, finished_at=? WHERE id=?", (status, attempts, 1 if uncertain else 0, err, dbm.now_iso(), call_id))

    def _run_call(self, job_id: str, work_id: str, page_key: str, op: str, prompt: str, instructions: str, *, work_dir: Path,
                  images: tuple[Path, ...] = (), output_schema: dict[str, Any] | None = None, model: str | None = None,
                  reasoning_effort: str | None = None, fingerprint: str = "", on_artifact: Callable[[Path], None] | None = None) -> bk.ExecutionResult:
        if self._is_cancelled(job_id):
            raise InterruptedError()
        call_id, emitted = dbm.new_id(), []
        task_id = f"{job_id}:{call_id}"
        with self.db.transaction():
            self.db.execute("INSERT INTO calls(id, job_id, work_id, page_key, stage, status, image_attempts, uncertain, fingerprint, error, created_at) VALUES(?,?,?,?,?,'pending',0,0,?,'',?)",
                            (call_id, job_id, work_id, page_key, op, fingerprint, dbm.now_iso()))
        with self._lock:
            cancelled = job_id in self._cancel_requested
            if not cancelled:
                self._active_tasks.setdefault(job_id, set()).add(task_id)
        if cancelled:
            self._finish_call(call_id, "cancelled", 0, False, "用户已停止任务。")
            raise InterruptedError()

        def on_event(ev: dict[str, Any]) -> None:
            if self._is_cancelled(job_id):
                with suppress(Exception):
                    self.backend.cancel(task_id)
            if not isinstance(ev, dict):
                return
            if ev.get("type") == "approval_required" and (rid := str(ev.get("request_id") or "")):
                with self._lock:
                    self._pending.setdefault(job_id, {})[rid] = {"task_id": task_id, "interaction": ev.get("interaction") or {}}
                self._emit("job.interaction", {"job_id": job_id, "work_id": work_id, "page_key": page_key, "request_id": rid, "interaction": ev.get("interaction") or {}})
            elif ev.get("type") == "progress":
                phase = str(ev.get("phase") or "")
                msg = _THINKING_MSG[op] if (phase == "thinking" and op in _THINKING_MSG) else str(ev.get("message") or "")
                with self._lock:
                    stage = "repair" if (op == "image" and (cur := self._busy_pages.get((work_id, page_key))) is not None and cur["job_id"] == job_id and cur["stage"] == "repair") else op
                self._set_page_progress(job_id, work_id, page_key, stage, phase, msg, detail=str(ev.get("detail") or ""))
            elif ev.get("type") == "artifact":
                emitted.append(Path(str(ev.get("path") or "")))

        def salvage() -> bool:
            for p in (x for x in emitted if on_artifact and str(x) and x.is_file()):
                with suppress(Exception):
                    on_artifact(p)
                    return True
            return False

        policy = bk.policy_for(op)
        req = bk.ExecutionRequest(task_id=task_id, operation=op, prompt=prompt, instructions=instructions, work_dir=work_dir, output_schema=output_schema, images=images, model=model or None, reasoning_effort=reasoning_effort, stage_policy=policy, limits=bk.limits_for(op))
        try:
            res = self.backend.start(req, on_event)
            if not policy.allow_image and (emitted or res.artifacts or "image" in res.capabilities or int(res.image_attempts or 0) > 0):
                raise bk.ExecutionError("非绘图阶段越界触发了绘图，已拦截。", "policy_violation", uncertain=bool(res.image_pending), image_attempts=max(int(res.image_attempts or 0), len(res.artifacts), len(emitted), 1 if "image" in res.capabilities else 0))
            if op == "image" and not res.artifacts:
                if int(res.image_attempts or 0) > 0 or bool(res.image_pending) or "image" in res.capabilities:
                    raise bk.ExecutionError("绘图完成但未返回可保存的图片。", "image_unavailable", uncertain=True, image_attempts=max(int(res.image_attempts or 0), 1))
                hint = f"（助手回复：{s}）" if (s := " ".join((res.text or "").split())[:220]) else ""
                raise bk.ExecutionError(f"助手本轮未调用绘图工具，没有生成图片{hint}。请点击「重画此页」重试。", "image_unavailable", uncertain=False, image_attempts=0)
            att = max(int(res.image_attempts or 0), 1 if op == "image" else 0)
            self._finish_call(call_id, "completed", att, False, "")
            return res
        except InterruptedError:
            self._finish_call(call_id, "cancelled", 1 if salvage() else 0, False, "用户已停止任务。")
            raise
        except Exception as exc:
            salvaged = salvage()
            is_ee = isinstance(exc, bk.ExecutionError)
            unc = bool(exc.uncertain or exc.image_pending) if is_ee else (op == "image")
            att = max(int(exc.image_attempts or 0) if is_ee else 0, 1 if (salvaged or (op == "image" and unc)) else 0)
            st = "violation" if (is_ee and exc.category == "policy_violation") else ("uncertain" if unc else "failed")
            self._finish_call(call_id, st, att, unc, str(exc)[:1000])
            raise
        finally:
            with self._lock:
                if (tasks := self._active_tasks.get(job_id)) is not None:
                    tasks.discard(task_id)
                    if not tasks:
                        self._active_tasks.pop(job_id, None)
                if job_id in self._pending:
                    self._pending[job_id] = {rid: e for rid, e in self._pending[job_id].items() if e.get("task_id") != task_id}

    def _save_candidate(self, work_id: str, page_key: str, job_id: str, sb_rev: int, page_msha: str, prompt_sha: str, path: Path) -> dict[str, Any]:
        if not path.is_file() or not (raw := path.read_bytes()):
            raise bk.ExecutionError("绘图结果文件缺失或为空。", "image_unavailable", uncertain=True)
        cid, isha, ts = dbm.new_id(), models.sha256_bytes(raw), dbm.now_iso()
        rel = f"works/{work_id}/candidates/{cid}.png"
        dbm.atomic_write_bytes(self.db.safe_path(rel), raw)
        with self.db.transaction():
            self.db.execute("INSERT INTO candidates(id, work_id, page_key, job_id, storyboard_rev, manuscript_sha256, prompt_sha256, image_path, image_sha256, status, created_at) VALUES(?,?,?,?,?,?,?,?,?,'ready',?)", (cid, work_id, page_key, job_id, sb_rev, page_msha, prompt_sha, rel, isha, ts))
            self.db.execute("UPDATE works SET updated_at=? WHERE id=?", (ts, work_id))
        cand = _cand(self.db.query_one("SELECT * FROM candidates WHERE id=?", (cid,)) or {})
        self._emit("candidate.created", {"work_id": work_id, "job_id": job_id, "page_key": page_key, "candidate": cand})
        return cand

    def _run_text_check(self, job_id: str, work_id: str, cand: dict[str, Any], spec: dict[str, Any], model: str, job_dir: Path, *, reuse: bool = False) -> dict[str, Any]:
        pk, binding = cand["page_key"], text_check.text_check_binding(cand["page_key"], cand["image_sha256"], models.page_manuscript_sha256(spec, cand["page_key"]), model)
        if reuse and text_check.is_check_reusable(cand["text_check"], binding):
            return cand["text_check"]
        prompt, instructions = text_check.blind_read_request()
        res = self._run_call(job_id, work_id, pk, "text_read", prompt, instructions, work_dir=job_dir, images=(self.db.safe_path(cand["image_path"]),), output_schema=text_check.BLIND_READ_SCHEMA, model=model, reasoning_effort="medium", fingerprint=cand["image_sha256"])
        obs = text_check.parse_blind_read(res.text)
        result = {"binding": binding, "observations": obs, **text_check.compare_page_text(models.extract_page_text_requirements(spec, pk), obs)}
        with self.db.transaction():
            self.db.execute("UPDATE candidates SET text_check_json=? WHERE id=?", (json.dumps(result, ensure_ascii=False), cand["id"]))
        self._emit("candidate.checked", {"work_id": work_id, "job_id": job_id, "page_key": pk, "candidate_id": cand["id"], "kind": "text_check", "text_check": result})
        return result

    def _run_visual_review(self, job_id: str, work_id: str, cand: dict[str, Any], spec: dict[str, Any], settings: dict[str, Any],
                           ps: dict[str, Any] | None, ref_paths: tuple[Path, ...], job_dir: Path, rev_ctx: dict[str, Any] | None = None) -> dict[str, Any]:
        pk, binding = cand["page_key"], text_check.text_check_binding(cand["page_key"], cand["image_sha256"], models.page_manuscript_sha256(spec, cand["page_key"]), settings["model"])
        res = self._run_call(job_id, work_id, pk, "review", prompts.visual_review_prompt(spec, pk, revision_context=rev_ctx, project_settings=ps, has_references=bool(ref_paths)),
                             prompts.compose_instructions(settings["system_prompt"], settings["personal_prompt"], ps), work_dir=job_dir,
                             images=(self.db.safe_path(cand["image_path"]), *ref_paths), output_schema=text_check.REVIEW_SCHEMA, model=settings["model"], reasoning_effort=settings.get("reasoning_effort"), fingerprint=cand["image_sha256"])
        raw = _jload(res.text) or {}
        with suppress(bk.ExecutionError):
            raw = bk.validate_json_output(res.text, text_check.REVIEW_SCHEMA)
        review = text_check.evaluate_visual_review(raw, binding, revision=rev_ctx)
        with self.db.transaction():
            self.db.execute("UPDATE candidates SET review_json=? WHERE id=?", (json.dumps(review, ensure_ascii=False), cand["id"]))
        self._emit("candidate.checked", {"work_id": work_id, "job_id": job_id, "page_key": pk, "candidate_id": cand["id"], "kind": "review", "review": review})
        return review

    def _refine_revision_note(self, job_id: str, work_id: str, page_key: str, snap: dict[str, Any], source_path: Path,
                              selected_issues: list[dict[str, Any]], user_note: str, target_mode: str) -> str:
        spec, settings, ps = snap["spec"], snap["settings"], snap["project_settings"]
        (page_dir := self.db.safe_path(f"works/{work_id}/jobs/{job_id}/pages/{page_key}")).mkdir(parents=True, exist_ok=True)
        self._set_page_progress(job_id, work_id, page_key, "review", "refining", "正在结合当前画稿润色正向定位指令…")
        p = prompts.revision_refine_prompt(spec, page_key, selected_issues, user_note=user_note, target_mode=target_mode)
        instr = prompts.compose_instructions(settings["system_prompt"], settings["personal_prompt"], ps)
        try:
            res = self._run_call(job_id, work_id, page_key, "review", p, instr, work_dir=page_dir, images=(source_path,), output_schema=prompts.REVISION_REFINE_SCHEMA, model=settings["model"], reasoning_effort=settings.get("reasoning_effort"))
            parsed = bk.validate_json_output(res.text, prompts.REVISION_REFINE_SCHEMA)
            refined = str(parsed.get("positive_instruction") or "").strip()
            if not refined:
                raise ValueError("empty")
        except InterruptedError:
            raise
        except Exception as exc:
            if self._is_cancelled(job_id):
                raise InterruptedError() from exc
            if isinstance(exc, bk.ExecutionError) and exc.category == "policy_violation":
                raise
            self._set_page_progress(job_id, work_id, page_key, "review", "refine_fallback", "看图润色未返回有效结构，已沿用原说明继续绘制…")
            return user_note
        self._set_page_progress(job_id, work_id, page_key, "review", "refined", "已根据当前画稿润色正向定位指令，准备重绘…")
        return f"{user_note}\n\n【AI 看图正向定位指令】\n{refined}" if user_note else refined

    def _draw_and_check_one(self, job_id: str, work_id: str, page_key: str, snap: dict[str, Any], prompt: str, images: tuple[Path, ...],
                            *, rev_ctx: dict[str, Any] | None = None, auto_repair: bool = False, auto_adopt: bool = False) -> None:
        spec, sb_rev, settings, ps = snap["spec"], int(snap["storyboard_rev"]), snap["settings"], snap["project_settings"]
        msha = models.page_manuscript_sha256(spec, page_key)
        (page_dir := self.db.safe_path(f"works/{work_id}/jobs/{job_id}/pages/{page_key}")).mkdir(parents=True, exist_ok=True)
        instr = prompts.compose_instructions(settings["system_prompt"], settings["personal_prompt"], ps)
        refs = tuple(self.db.safe_path(r["frozen_rel_path"]) for r in snap["references"])

        def draw_step(p: str, imgs: tuple[Path, ...]) -> dict[str, Any]:
            psha = models.sha256_text(p)
            res = self._run_call(job_id, work_id, page_key, "image", p, instr, work_dir=page_dir, images=imgs, model=settings["model"], reasoning_effort=settings.get("reasoning_effort"), fingerprint=msha,
                                 on_artifact=lambda path: self._save_candidate(work_id, page_key, job_id, sb_rev, msha, psha, path))
            return self._save_candidate(work_id, page_key, job_id, sb_rev, msha, psha, res.artifacts[0])

        def review_step(msg: str, ctx: dict[str, Any] | None) -> dict[str, Any] | None:
            if not settings["enable_visual_review"]:
                return None
            self._set_page_progress(job_id, work_id, page_key, "review", "reviewing", msg)
            return self._run_visual_review(job_id, work_id, cand, spec, settings, ps, refs, page_dir, ctx)
        self._set_page_progress(job_id, work_id, page_key, "image", "drawing", "正在按修订要求重绘页面…" if rev_ctx else "正在绘制整页画稿…")
        cand = draw_step(prompt, images)
        self._set_page_progress(job_id, work_id, page_key, "text_read", "checking", "画稿已出，正在独立盲读核对文字…")
        tc = self._run_text_check(job_id, work_id, cand, spec, settings["model"], page_dir)
        review = review_step("文字核对完成，正在进行 5 维视觉复核…", rev_ctx)
        att_row = self.db.query_one("SELECT COALESCE(SUM(CASE WHEN image_attempts>0 THEN image_attempts WHEN uncertain=1 OR status IN ('completed','pending','uncertain') THEN 1 ELSE 0 END),0) AS n FROM calls WHERE work_id=? AND page_key=? AND stage='image' AND fingerprint=?", (work_id, page_key, msha))
        if auto_repair and settings["enable_auto_repair"] and tc["decision"] == "differ" and int(att_row["n"] if att_row else 0) < AUTO_REPAIR_BUDGET:
            issues = list({i["id"]: i for i in tc["issues"] if i.get("certainty") != "uncertain"}.values())
            if issues:
                prior_id = cand["id"]
                self._set_page_progress(job_id, work_id, page_key, "repair", "repairing", "发现明确文字差异，正在自动定向修复…")
                cand = draw_step(prompts.targeted_revision_prompt(spec, page_key, issues, project_settings=ps, references_meta=tuple(snap["references"])), (self.db.safe_path(cand["image_path"]), *refs))
                self._set_page_progress(job_id, work_id, page_key, "text_read", "checking", "自动修复画稿已出，正在重新核对文字…")
                tc = self._run_text_check(job_id, work_id, cand, spec, settings["model"], page_dir)
                review = review_step("正在复核自动修复后的画面…", {"prior_candidate_id": prior_id, "issues": issues})
        if auto_adopt and tc["decision"] == "pass" and (review is None or review["decision"] == "pass") and (prow := self.db.query_one("SELECT adopted_candidate_id FROM pages WHERE work_id=? AND page_key=?", (work_id, page_key))) and not prow["adopted_candidate_id"]:
            self.adopt_candidate(work_id, page_key, cand["id"])

    def start_draw(self, work_id: str, page_keys: list[str] | None = None, request_id: str = "", sync: bool = False) -> dict[str, Any]:
        existing, work, sb_rev, spec, sb_sha, req_id = self._prepare(work_id, request_id)
        if existing:
            return existing
        sb_keys = [p["page_key"] for p in spec["pages"]]
        if page_keys is not None:
            if not isinstance(page_keys, (list, tuple)) or not page_keys or not all(isinstance(k, str) for k in page_keys) or len(set(page_keys)) != len(page_keys) or any(k not in sb_keys for k in page_keys):
                _bad("指定的页面列表无效、重复或不在当前分镜中。")
            targets = list(page_keys)
        else:
            ready_shas: dict[str, set[str]] = {}
            sql = ("SELECT page_key, manuscript_sha256 FROM candidates WHERE work_id=? AND status='ready' "
                   "UNION SELECT p.page_key, c.manuscript_sha256 FROM pages p JOIN candidates c ON c.id=p.adopted_candidate_id WHERE p.work_id=? AND p.adopted_candidate_id IS NOT NULL")
            for r in self.db.query_all(sql, (work_id, work_id)):
                ready_shas.setdefault(r["page_key"], set()).add(r["manuscript_sha256"])
            targets = [pk for pk in sb_keys if models.page_manuscript_sha256(spec, pk) not in ready_shas.get(pk, ())]
            if not targets:
                _bad("所有页面都已有对应当前分镜的画稿，无需重复绘制；如需重画请在分镜中勾选目标页或在画稿区点击「重画此页」。")

        def worker(jid: str, s: dict[str, Any]) -> str:
            warnings, runnable, refs = [], [], tuple(self.db.safe_path(r["frozen_rel_path"]) for r in s["references"])
            for pk in s["page_keys"]:
                if self._is_cancelled(jid):
                    raise InterruptedError()
                if self.db.query_one("SELECT 1 FROM calls WHERE work_id=? AND page_key=? AND stage='image' AND uncertain=1 AND (fingerprint='' OR fingerprint=?) LIMIT 1", (work_id, pk, models.page_manuscript_sha256(s["spec"], pk))):
                    msg = f"页面 {pk} 存在未确认的绘图调用，已跳过；如需重画请显式发起单页重画。"
                    warnings.append(msg)
                    self._release_page(jid, work_id, pk)
                    self._emit("job.progress", {"job_id": jid, "work_id": work_id, "page_key": pk, "stage": "image", "phase": "skipped_uncertain", "warning": True, "message": msg})
                else:
                    runnable.append(pk)
            if not runnable:
                return "；".join(warnings)
            def draw_one(pk: str) -> None:
                try:
                    with self._page_slot(jid, work_id, pk):
                        self._draw_and_check_one(jid, work_id, pk, s, prompts.full_page_draw_prompt(s["spec"], pk, s["project_settings"], tuple(s["references"])), refs, auto_repair=True, auto_adopt=True)
                finally:
                    self._release_page(jid, work_id, pk)

            if len(runnable) == 1:
                draw_one(pk0 := runnable[0])
                self._emit("job.progress", {"job_id": jid, "work_id": work_id, "page_key": pk0, "stage": "done", "phase": "page_done", "message": "本页已完成"})
                return "；".join(warnings)
            def run_page(pk: str) -> tuple[str, Exception | None]:
                if self._is_cancelled(jid):
                    self._release_page(jid, work_id, pk)
                    return pk, InterruptedError()
                try:
                    draw_one(pk)
                except Exception as exc:  # noqa: BLE001
                    if self._is_cancelled(jid):
                        return pk, InterruptedError()
                    msg, (det, cat) = _page_err_msg(pk, exc), _exc_detail(exc)
                    with self._lock:
                        if (info := self._active_jobs.get(jid)) is not None:
                            info["page_errors"][pk] = {"message": msg, "detail": det}
                    self._emit("job.progress", {"job_id": jid, "work_id": work_id, "page_key": pk, "stage": "image", "phase": "page_failed", "warning": True, "message": msg, "error_detail": det, "error_category": cat})
                    return pk, exc
                self._emit("job.progress", {"job_id": jid, "work_id": work_id, "page_key": pk, "stage": "done", "phase": "page_done", "message": "本页已完成"})
                return pk, None
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(runnable), 4)) as pool:
                results = [f.result() for f in [pool.submit(run_page, pk) for pk in runnable]]
            if self._is_cancelled(jid):
                raise InterruptedError()
            failed = [(pk, exc) for pk, exc in results if exc is not None]
            if len(failed) == len(runnable):
                raise failed[0][1]
            warnings.extend(_page_err_msg(pk, exc) for pk, exc in failed)
            return "；".join(warnings)

        return self._submit_job(work, sb_rev, spec, sb_sha, "draw", req_id, worker, sync=sync, extra={"page_keys": targets})

    def revise_page(self, work_id: str, page_key: str, candidate_id: str, selected_issue_ids: list[str] | tuple[str, ...] = (),
                    note: str = "", request_id: str = "", sync: bool = False, refine_prompt: bool = False) -> dict[str, Any]:
        existing, work, sb_rev, spec, sb_sha, req_id = self._prepare(work_id, request_id, page_key)
        if existing:
            return existing
        cand, cand_path = self._require_cand(work_id, candidate_id, page_key)
        pool = {i["id"]: i for src in (cand["text_check"], cand["review"]) if isinstance(src, dict) for i in (src.get("issues") or []) if isinstance(i, dict) and isinstance(i.get("id"), str)}
        clean_note = (note or "").strip() if isinstance(note, str) else _bad("修订说明必须是文字。")
        if len(clean_note) > 4000:
            _bad("修订说明不能超过 4000 字。")
        if not isinstance(refine_prompt, bool):
            _bad("参数 refine_prompt 必须是布尔值。")
        selected = [pool[iid] if isinstance(iid, str) and iid in pool else _bad(f"找不到对应的问题编号：{iid}") for iid in dict.fromkeys(selected_issue_ids or ())]
        if not selected and not clean_note:
            _bad("请至少勾选一个待修问题，或填写补充修订说明。")

        def worker(jid: str, s: dict[str, Any]) -> str:
            with self._page_slot(jid, work_id, page_key):
                refs, src_path = tuple(self.db.safe_path(r["frozen_rel_path"]) for r in s["references"]), self.db.safe_path(s["source_rel_path"])
                eff_note = self._refine_revision_note(jid, work_id, page_key, s, src_path, s["selected_issues"], s["note"], "revise") if s.get("refine_prompt") else s["note"]
                p = prompts.targeted_revision_prompt(s["spec"], page_key, s["selected_issues"], user_note=eff_note, project_settings=s["project_settings"], references_meta=tuple(s["references"]))
                self._draw_and_check_one(jid, work_id, page_key, s, p, (src_path, *refs), rev_ctx={"prior_candidate_id": candidate_id, "issues": s["selected_issues"], "user_note": eff_note})
            return ""

        return self._submit_job(work, sb_rev, spec, sb_sha, "revise", req_id, worker, sync=sync, source_copy=(candidate_id, cand_path),
                                extra={"page_keys": [page_key], "source_candidate_id": candidate_id, "selected_issues": selected, "note": clean_note, "refine_prompt": bool(refine_prompt)})

    def redraw_page(self, work_id: str, page_key: str, request_id: str = "", sync: bool = False, *,
                    note: str = "", refine_prompt: bool = False, source_candidate_id: str = "") -> dict[str, Any]:
        existing, work, sb_rev, spec, sb_sha, req_id = self._prepare(work_id, request_id, page_key)
        if existing:
            return existing
        clean_note = (note or "").strip() if isinstance(note, str) else _bad("重画说明必须是文字。")
        if len(clean_note) > 4000:
            _bad("重画说明不能超过 4000 字。")
        if not isinstance(refine_prompt, bool):
            _bad("参数 refine_prompt 必须是布尔值。")
        src_cid = (source_candidate_id or "").strip() if isinstance(source_candidate_id, str) else _bad("来源候选编号必须是文字。")
        source_copy = (src_cid, self._require_cand(work_id, src_cid, page_key)[1]) if src_cid else None

        def worker(jid: str, s: dict[str, Any]) -> str:
            with self._page_slot(jid, work_id, page_key):
                refs, eff_note = tuple(self.db.safe_path(r["frozen_rel_path"]) for r in s["references"]), s.get("note", "")
                if s.get("refine_prompt") and s.get("source_rel_path"):
                    eff_note = self._refine_revision_note(jid, work_id, page_key, s, self.db.safe_path(s["source_rel_path"]), [], eff_note, "clean_redraw")
                p = prompts.full_page_draw_prompt(s["spec"], page_key, s["project_settings"], tuple(s["references"]), user_note=eff_note)
                self._draw_and_check_one(jid, work_id, page_key, s, p, refs)
            return ""

        return self._submit_job(work, sb_rev, spec, sb_sha, "redraw", req_id, worker, sync=sync, source_copy=source_copy,
                                extra={"page_keys": [page_key], "note": clean_note, "refine_prompt": bool(refine_prompt), "source_candidate_id": src_cid})

    def check_candidate(self, work_id: str, candidate_id: str, deep_review: bool = False, request_id: str = "", sync: bool = False) -> dict[str, Any]:
        existing, work, sb_rev, spec, sb_sha, req_id = self._prepare(work_id, request_id)
        if existing:
            return existing
        cand, _ = self._require_cand(work_id, candidate_id)
        if cand["page_key"] not in [p["page_key"] for p in spec["pages"]]:
            _bad(f"分镜中找不到页面「{cand['page_key']}」。")

        def worker(jid: str, s: dict[str, Any]) -> str:
            with self._page_slot(jid, work_id, cand["page_key"]):
                (jdir := self.db.safe_path(f"works/{work_id}/jobs/{jid}")).mkdir(parents=True, exist_ok=True)
                self._set_page_progress(jid, work_id, cand["page_key"], "text_read", "checking", "正在独立盲读核对文字…")
                self._run_text_check(jid, work_id, cand, s["spec"], s["settings"]["model"], jdir, reuse=True)
                if s["deep_review"]:
                    self._set_page_progress(jid, work_id, cand["page_key"], "review", "reviewing", "正在进行 5 维视觉复核…")
                    self._run_visual_review(jid, work_id, cand, s["spec"], s["settings"], s["project_settings"], tuple(self.db.safe_path(r["frozen_rel_path"]) for r in s["references"]), jdir)
            return ""

        return self._submit_job(work, sb_rev, spec, sb_sha, "check", req_id, worker, sync=sync, copy_refs=bool(deep_review),
                                extra={"page_keys": [cand["page_key"]], "candidate_id": candidate_id, "deep_review": bool(deep_review)})

    def adopt_candidate(self, work_id: str, page_key: str, candidate_id: str) -> dict[str, Any]:
        self._require_work(work_id)
        cand, _ = self._require_cand(work_id, candidate_id, page_key)
        if self.db.query_one("SELECT id FROM pages WHERE work_id=? AND page_key=?", (work_id, page_key)) is None:
            raise dbm.NotFoundError(f"找不到页面：{page_key}")
        ts = dbm.now_iso()
        with self.db.transaction():
            self.db.execute("UPDATE pages SET adopted_candidate_id=?, adopted_at=? WHERE work_id=? AND page_key=?", (candidate_id, ts, work_id, page_key))
            self.db.execute("UPDATE works SET updated_at=? WHERE id=?", (ts, work_id))
        self._emit("page.adopted", {"work_id": work_id, "page_key": page_key, "candidate_id": candidate_id})
        return {"work_id": work_id, "page_key": page_key, "adopted_candidate_id": candidate_id, "adopted_at": ts, "candidate": cand}

    def adopt_candidates(self, work_id: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        self._require_work(work_id)
        if not isinstance(items, list) or not items or len(items) > 20:
            _bad("待采用列表必须包含 1 到 20 项。")
        pairs, seen = [], set()
        for item in items:
            pk, cid = (item.get("page_key"), item.get("candidate_id")) if isinstance(item, dict) else (None, None)
            if not isinstance(pk, str) or not (pk := pk.strip()) or not isinstance(cid, str) or not (cid := cid.strip()):
                _bad("待采用项必须是对象，并包含有效的 page_key 与 candidate_id。")
            if pk in seen:
                _bad(f"页面「{pk}」在待采用列表中重复。")
            seen.add(pk)
            pairs.append((pk, cid))
        for pk, cid in pairs:
            self._require_cand(work_id, cid, pk)
            if self.db.query_one("SELECT id FROM pages WHERE work_id=? AND page_key=?", (work_id, pk)) is None:
                raise dbm.NotFoundError(f"找不到页面：{pk}")
        ts = dbm.now_iso()
        with self.db.transaction():
            for pk, cid in pairs:
                self.db.execute("UPDATE pages SET adopted_candidate_id=?, adopted_at=? WHERE work_id=? AND page_key=?", (cid, ts, work_id, pk))
            self.db.execute("UPDATE works SET updated_at=? WHERE id=?", (ts, work_id))
        adopted = [{"page_key": pk, "adopted_candidate_id": cid, "adopted_at": ts} for pk, cid in pairs]
        self._emit("page.adopted", {"work_id": work_id, "adopted": adopted, "count": len(adopted)})
        return {"work_id": work_id, "adopted": adopted, "count": len(adopted)}

    def read_candidate_image(self, work_id: str, candidate_id: str) -> tuple[bytes, str, str]:
        self._require_work(work_id)
        cand, path = self._require_cand(work_id, candidate_id)
        return path.read_bytes(), "image/png", f"{cand['page_key']}-{candidate_id[:8]}.png"

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        if self.db.query_one("SELECT id FROM jobs WHERE id=?", (job_id,)) is None:
            raise dbm.NotFoundError(f"找不到任务：{job_id}")
        with self._slot_cond:
            self._cancel_requested.add(job_id)
            task_ids = list(self._active_tasks.get(job_id, ()))
            self._pending.pop(job_id, None)
            self._slot_cond.notify_all()
        for task_id in task_ids:
            with suppress(Exception):
                self.backend.cancel(task_id)
        with self.db.transaction():
            self.db.execute("UPDATE jobs SET status='cancelled', updated_at=? WHERE id=? AND status IN ('queued','running')", (dbm.now_iso(), job_id))
        return self.get_job(job_id)

    def respond_interaction(self, job_id: str, request_id: str, answer: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if (entry := self._pending.get(job_id, {}).get(request_id)) is None:
                raise dbm.NotFoundError("找不到待处理的确认请求，可能已结束。")
            if err := bk.answer_error(entry["interaction"], answer):
                _bad(err)
            task_id = entry["task_id"]
        self.backend.respond(task_id, request_id, answer)
        with self._lock:
            self._pending.get(job_id, {}).pop(request_id, None)
        self._emit("job.interaction_resolved", {"job_id": job_id, "request_id": request_id})
        return {"job_id": job_id, "request_id": request_id, "status": "submitted"}
