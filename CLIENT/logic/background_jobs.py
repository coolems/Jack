"""Turn-owned background jobs: start a tool call, continue the loop, collect it by id.

A job is an asyncio task created by the ReAct loop. It is owned by the turn: when the
loop exits, ``close()`` signals every running job to stop and clears the registry.
The registry tracks id, tool, status, elapsed time, optional timeout and a per-job
``threading.Event`` passed to ToolExecutor so python_exec can kill its child process
(cancel / timeout / turn end) instead of running on detached.
"""

import asyncio
import logging
import threading
import time

from client_config import FILE_EXEC_MAX_TIMEOUT

from app.background_job_schema import (
    BACKGROUND_TOOLS,
    START_NAME,
    COLLECT_NAME,
    STATUS_NAME,
    CANCEL_NAME,
)
from .tool_arguments import argument_problem

logger = logging.getLogger("COOLEMS.Logic.BackgroundJobs")

#: Max uncollected jobs alive at once (running or finished-but-not-collected).
MAX_UNCOLLECTED_JOBS = 3
#: How long a cooperative tool (python_exec) gets to stop after its cancel event is set.
CANCEL_GRACE_SECONDS = 8.0
#: Only these tools read the per-job cancel event (python_exec's poll loop checks it).
COOPERATIVE_TOOLS = frozenset({"python_exec"})


class BackgroundJob:
    """One background tool call and its state."""

    def __init__(self, job_id: str, tool: str, arguments: dict, timeout):
        self.id = job_id
        self.tool = tool
        self.arguments = arguments
        self.timeout = timeout
        self.started_at = time.monotonic()
        self.finished_at = None
        self.status = "running"          # running | done | failed | timed_out | cancelled
        self.result = ""
        self.cancel_requested = False
        self.timed_out = False
        self.cancel_event = threading.Event()
        self.tool_task = None            # asyncio.Task wrapping execute(...)
        self.task = None                 # asyncio.Task running _run(...)


class BackgroundJobs:
    """Per-turn registry of background jobs."""

    def __init__(self, max_jobs: int = MAX_UNCOLLECTED_JOBS,
                 cancel_grace: float = CANCEL_GRACE_SECONDS):
        self.jobs = {}
        self.sequence = 0
        self._max_jobs = int(max_jobs)
        self._grace = float(cancel_grace)

    # ------------------------------------------------------------------ dispatch

    async def handle(self, name, args, schema, execute):
        """Handle one background-job control call owned by the loop.

        ``schema`` is the turn's name -> function-def map; ``execute(tool, arguments,
        cancel_event)`` runs one tool call (the loop binds it to ToolExecutor)."""
        if not isinstance(args, dict):
            return "Error: arguments must be an object."
        if name == COLLECT_NAME:
            return await self._collect(args)
        if name == STATUS_NAME:
            return self._status(args)
        if name == CANCEL_NAME:
            return await self._cancel(args)
        if name == START_NAME:
            return self._start(args, schema, execute)
        return f"Error: unknown background job tool '{name}'."

    def _start(self, args, schema, execute):
        tool = args.get("tool")
        if not isinstance(tool, str) or tool not in BACKGROUND_TOOLS:
            return ("Error: this tool cannot run as a background job. Supported: "
                    + ", ".join(BACKGROUND_TOOLS) + ".")
        if tool not in schema:
            return (f"Error: '{tool}' is not in this turn's schema. Load it first "
                    "(request_tools) and then start the background job.")
        arguments = args.get("arguments")
        problem = argument_problem(arguments, schema[tool].get("parameters"))
        if problem:
            return "Error: " + problem
        timeout = self._timeout_value(args.get("timeout_seconds"))
        if isinstance(timeout, str):
            return timeout
        if len(self.jobs) >= self._max_jobs:
            return (f"Error: collect or cancel an existing background job first "
                    f"(limit {self._max_jobs}).")
        self.sequence += 1
        job_id = f"job-{self.sequence}"
        job = BackgroundJob(job_id, tool, arguments, timeout)
        job.task = asyncio.create_task(self._run(job, execute))
        self.jobs[job_id] = job
        timeout_note = f" with a {timeout:g}s time limit" if timeout is not None else ""
        logger.info("[BACKGROUND] started %s (%s%s)", job_id, tool, timeout_note)
        return (f"Started {job_id} ({tool}{timeout_note}). Continue other work, then "
                f"collect_background_job(id='{job_id}') for the result. "
                "check_background_jobs shows status; cancel_background_job stops it.")

    @staticmethod
    def _timeout_value(raw):
        if raw is None:
            return None
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return "Error: timeout_seconds must be a number of seconds (1-3600)."
        if raw <= 0 or raw > FILE_EXEC_MAX_TIMEOUT:
            return f"Error: timeout_seconds must be between 1 and {FILE_EXEC_MAX_TIMEOUT}."
        return float(raw)

    # ------------------------------------------------------------------ execution

    async def _run(self, job: BackgroundJob, execute):
        """Run one job; never raises (the outcome is stored on the job)."""
        tool_task = None
        result = None
        error = None
        try:
            tool_task = asyncio.ensure_future(
                execute(job.tool, job.arguments, job.cancel_event)
            )
            job.tool_task = tool_task
            try:
                if job.timeout is not None:
                    result = await asyncio.wait_for(
                        asyncio.shield(tool_task), timeout=job.timeout
                    )
                else:
                    result = await tool_task
            except asyncio.TimeoutError:
                job.timed_out = True
                job.cancel_event.set()
                result = await self._stop_tool_task(job, tool_task)
            except asyncio.CancelledError:
                job.cancel_event.set()
                if not tool_task.done():
                    tool_task.cancel()
                    await asyncio.gather(tool_task, return_exceptions=True)
                if not job.cancel_requested:
                    job.cancel_requested = True
        except asyncio.CancelledError:
            job.cancel_event.set()
            job.cancel_requested = True
            if tool_task is not None and not tool_task.done():
                tool_task.cancel()
                await asyncio.gather(tool_task, return_exceptions=True)
        except Exception as exc:  # a tool raising must become a job outcome, never crash the loop
            error = exc
        finally:
            job.finished_at = time.monotonic()
            self._settle(job, result, error)
            if job.status == "running":
                job.status = "failed"
                job.result = f"Error: background job {job.id} ended without a result."
            logger.info("[BACKGROUND] %s (%s) -> %s", job.id, job.tool, job.status)

    async def _stop_tool_task(self, job: BackgroundJob, tool_task):
        """Stop a task whose timeout fired. Cooperative tools get a grace period."""
        if job.tool in COOPERATIVE_TOOLS:
            try:
                return await asyncio.wait_for(asyncio.shield(tool_task), timeout=self._grace)
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                pass
        if not tool_task.done():
            tool_task.cancel()
            await asyncio.gather(tool_task, return_exceptions=True)
        return None

    def _settle(self, job: BackgroundJob, result, error):
        """Classify the finished job and build its result text."""
        if job.cancel_requested:
            job.status = "cancelled"
            job.result = f"Job {job.id} was cancelled."
            if isinstance(result, str) and result.strip():
                job.result += f"\nPartial result:\n{result}"
            return
        if job.timed_out:
            job.status = "timed_out"
            job.result = (f"Error: background job {job.id} exceeded its "
                          f"{job.timeout:g}s time limit and was stopped.")
            if isinstance(result, str) and result.strip():
                job.result += f"\nPartial result:\n{result}"
            return
        if error is not None:
            job.status = "failed"
            job.result = f"Error: background job {job.id} ({job.tool}) failed: {error}"
            return
        job.status = "done"
        job.result = result if isinstance(result, str) else str(result)

    # ------------------------------------------------------------------ control

    def _status(self, args):
        key = args.get("id")
        if key is not None:
            if not isinstance(key, str):
                return "Error: id must be a string."
            job = self.jobs.get(key)
            if job is None:
                return "Error: unknown or already collected background job id."
            return self._describe(job)
        if not self.jobs:
            return "No background jobs."
        return "\n".join(self._describe(job) for job in self.jobs.values())

    @staticmethod
    def _describe(job: BackgroundJob):
        elapsed = (job.finished_at or time.monotonic()) - job.started_at
        state = job.status
        if state == "running" and job.cancel_requested:
            state = "cancelling"
        line = f"{job.id}: {state} | tool={job.tool} | elapsed={elapsed:.1f}s"
        if job.timeout is not None:
            line += f" | timeout={job.timeout:g}s"
        if job.status != "running":
            line += f" | result={len(job.result)} chars"
        return line

    async def _collect(self, args):
        key = args.get("id")
        if not isinstance(key, str) or not key:
            return "Error: id must be a non-empty string."
        job = self.jobs.get(key)
        if job is None:
            return "Error: unknown or already collected background job id."
        wait = args.get("wait_seconds")
        if wait is not None:
            if isinstance(wait, bool) or not isinstance(wait, (int, float)) or wait < 0 \
                    or wait > FILE_EXEC_MAX_TIMEOUT:
                return (f"Error: wait_seconds must be between 0 and "
                        f"{FILE_EXEC_MAX_TIMEOUT}.")
            wait = float(wait)
        task = job.task
        if task is not None and not task.done():
            if wait is None:
                await asyncio.shield(task)
            else:
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=wait)
                except asyncio.TimeoutError:
                    return (f"{job.id} is still running after {wait:g}s "
                            f"({self._describe(job)}). Continue other work and collect "
                            "again, or use check_background_jobs to poll.")
        self.jobs.pop(key, None)
        return job.result if job.result else "(no result)"

    async def _cancel(self, args):
        key = args.get("id")
        if not isinstance(key, str) or not key:
            return "Error: id must be a non-empty string."
        job = self.jobs.get(key)
        if job is None:
            return "Error: unknown or already collected background job id."
        if job.status != "running":
            return (f"Job {key} already finished with status '{job.status}'; "
                    "nothing to cancel.")
        job.cancel_requested = True
        job.cancel_event.set()
        tool_task = job.tool_task
        if tool_task is not None and not tool_task.done():
            if job.tool in COOPERATIVE_TOOLS:
                try:
                    await asyncio.wait_for(asyncio.shield(tool_task), timeout=self._grace)
                except asyncio.TimeoutError:
                    tool_task.cancel()
                except asyncio.CancelledError:
                    pass
            else:
                tool_task.cancel()
        task = job.task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=self._grace)
            except asyncio.TimeoutError:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            except asyncio.CancelledError:
                pass
        logger.info("[BACKGROUND] cancel requested for %s -> %s", key, job.status)
        return f"Cancelled {key} ({job.tool}); its status is '{job.status}'."

    async def close(self):
        """Stop and forget every job still in the registry (called at loop exit)."""
        jobs = list(self.jobs.values())
        for job in jobs:
            job.cancel_requested = True
            job.cancel_event.set()
            if job.tool not in COOPERATIVE_TOOLS:
                task = job.tool_task
                if task is not None and not task.done():
                    task.cancel()
        pending = [job.task for job in jobs if job.task is not None and not job.task.done()]
        if pending:
            try:
                _done, still = await asyncio.wait(pending, timeout=self._grace)
            except Exception:
                still = set(pending)
            for job in jobs:
                if job.task in still:
                    if job.tool_task is not None and not job.tool_task.done():
                        job.tool_task.cancel()
                    job.task.cancel()
            if still:
                await asyncio.gather(*still, return_exceptions=True)
        self.jobs.clear()
