"""Native turn-control schema for turn-owned background jobs.

A background job is a tool call the ReAct loop starts as an asyncio task and collects
later by id. Only long-running, non-interactive tools that never need the live loop
(a consent-free read, python_exec, run_tests) are accepted - see BACKGROUND_TOOLS.
The four definitions below are injected into the turn schema only when one of those
tools is actually present in the schema.
"""

# Workspace reads: pure, fast, no consent card. Kept as a named group because the local
# tool hints and tests refer to "independent workspace reads".
READ_TOOLS = ("grep", "glob_files", "read_file", "list_files")

# Policy: what may run detached. Stateful / interactive tools (browser, desktop,
# ask_user_question, writes, image generation) stay synchronous where the loop can see
# their effects and their consent cards stay in order.
BACKGROUND_TOOLS = READ_TOOLS + ("python_exec", "run_tests")

START_NAME = "start_background_job"
COLLECT_NAME = "collect_background_job"
STATUS_NAME = "check_background_jobs"
CANCEL_NAME = "cancel_background_job"

JOB_TOOL_NAMES = frozenset((START_NAME, COLLECT_NAME, STATUS_NAME, CANCEL_NAME))


def _definition(name, description, properties, required=()):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": list(required),
                "additionalProperties": False,
            },
        },
    }


START = _definition(
    START_NAME,
    "Start a tool call as a turn-owned background job and return a job id immediately. "
    "The job keeps running while you continue other work. Supported tools: workspace "
    "reads, python_exec and run_tests - the tool must already be in your schema. "
    "Collect the result with collect_background_job, poll with check_background_jobs, "
    "or stop it with cancel_background_job.",
    {
        "tool": {"type": "string", "enum": list(BACKGROUND_TOOLS),
                 "description": "Tool to run in the background."},
        "arguments": {"type": "object",
                      "description": "Arguments object exactly as for a direct call of the tool."},
        "timeout_seconds": {
            "type": "integer",
            "description": "Optional time limit for this job (1-3600 seconds). On expiry the "
                           "job is stopped and its status becomes timed_out. Omit to let the "
                           "tool's own timeout apply.",
        },
    },
    required=("tool", "arguments"),
)

COLLECT = _definition(
    COLLECT_NAME,
    "Wait for a background job and return its result (consumes the job). With "
    "wait_seconds, waits at most that long: if the job is still running it returns "
    "its status without consuming it.",
    {
        "id": {"type": "string", "description": "Job id returned by start_background_job."},
        "wait_seconds": {
            "type": "integer",
            "description": "Optional maximum time to wait in this call (0-3600 seconds). "
                           "Omit to wait until the job finishes.",
        },
    },
    required=("id",),
)

STATUS = _definition(
    STATUS_NAME,
    "List background jobs with status and elapsed time (running / done / failed / "
    "timed_out / cancelled), or check one job by id. Does not consume results.",
    {"id": {"type": "string", "description": "Optional job id to check; all jobs when omitted."}},
)

CANCEL = _definition(
    CANCEL_NAME,
    "Stop a running background job by id. Its result is discarded.",
    {"id": {"type": "string", "description": "Job id returned by start_background_job."}},
    required=("id",),
)
