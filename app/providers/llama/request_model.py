"""The model id sent in an upstream request body.

The catalog/picker identity is the model file name from /props.model_path (e.g. a
'*.gguf' basename). An engine can serve that same model under its own name instead:
Strata takes it from its config model_name and reports it as /props.model_alias; its
request validation accepts the served name and rejects the file name. The endpoint's
own /props answer is the authority - the backend read it, so when it reports a
model_alias that is the id the engine accepts; otherwise the requested name goes out
unchanged. No alias name is hardcoded here.
"""


def request_model_for(api_url: str, model: str) -> str:
    """The model id to send to *api_url* in the request body (*model* when unknown)."""
    try:
        from .backend_registry import get_registry
        reg = get_registry()
        backend = reg.get_for_api_url(api_url) if reg is not None else None
        resolver = getattr(backend, "request_model", None)
        if callable(resolver):
            return resolver(model) or model
    except Exception:
        pass
    return model
