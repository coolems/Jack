"""Turn-owned background reads; normal tool authorization still applies at execution."""

import asyncio

from .tool_arguments import argument_problem

from app.read_task_schema import READ_TOOLS


class ReadTasks:
    def __init__(self):
        self.tasks = {}
        self.sequence = 0

    async def handle(self, name, args, schema, execute):
        if not isinstance(args, dict):
            return "Error: arguments must be an object."
        if name == "collect_background_read":
            key = args.get("id")
            task = self.tasks.get(key) if isinstance(key, str) else None
            if task is None:
                return "Error: unknown or already collected read id."
            try:
                return await task
            finally:
                self.tasks.pop(key, None)
        tool = args.get("tool")
        if tool not in READ_TOOLS or tool not in schema:
            return "Error: request the read tool schema first; only advertised workspace reads are supported."
        arguments = args.get("arguments")
        problem = argument_problem(arguments, schema[tool].get("parameters"))
        if problem:
            return "Error: " + problem
        if len(self.tasks) >= 3:
            return "Error: collect an outstanding read first (limit 3)."
        self.sequence += 1
        key = f"read-{self.sequence}"
        self.tasks[key] = asyncio.create_task(execute(tool, arguments))
        return f"Started {key}. Continue independent work, then collect_background_read with this id."

    async def close(self):
        for task in self.tasks.values():
            task.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        self.tasks.clear()
