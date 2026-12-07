"""Basalt provider package - everything specific to the Basalt serving engine.

The local fleet's TRANSPORT lives in app/providers/llama (backend registry, node
launcher, streaming): a Basalt node and a llama.cpp node are reached the same way.
What differs is each ENGINE's own behaviour, and that belongs here - one folder per
engine concern, starting with thinking control:

* thinking_effort/  one file per supported model family (qwen4.py, qwen3x.py, ...);
                    Basalt dialects disagree on how reasoning is controlled, so no
                    mechanism is ever merged into a shared default.

llama/thinking.py::ThinkingPolicy.from_props routes /props payloads carrying the
`basalt` key here; every other node keeps GGUF template discovery.
"""