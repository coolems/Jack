"""Honest answer for a turn whose image pixels never reached the model.

There is NO silent fallback any more: a model that cannot accept image input does not get
the images stripped and the question answered from text alone. The turn ends with the
message built here, so the agent says plainly "I can't see the image" and the user decides
what to do next (other model, other tool). OCR text extraction is a different job and is
never offered as a substitute for seeing.

Dependency-free on purpose (no client_config / app.providers imports): both provider call
paths and the tests load it directly.
"""

# Every backend words its refusal slightly differently, but all of them carry this phrase
# (llama: "vision is not available for this model right now", deepseek/openai/strata: the
# same sentence with their own backend name). The SERVER tags the WS frame with
# error_type="vision_not_available" and the CLIENT raises a plain RuntimeError carrying that
# message, so the text is the reliable signal on this side of the pipe.
_VISION_MARKER = "vision is not available"


def is_vision_unavailable_error(error: BaseException) -> bool:
    """True when the provider refused the request because it cannot accept image input."""
    return _VISION_MARKER in str(error).lower()


def vision_unavailable_reply(model: str = "", image_count: int = 0,
                             filenames=None) -> str:
    """Plain, honest answer for a turn whose pixels the model could not be given.

    Args:
        model: model name the turn ran on (named in the answer, so the user knows which one
            to switch away from). Empty -> "the current model".
        image_count: how many images were in flight (0/1 -> "the attached image").
        filenames: saved names of those images, when known; listed so the user still knows
            which file is meant.
    """
    if image_count > 1:
        what = f"the {image_count} attached images"
    else:
        what = "the attached image"

    names = [str(n).strip() for n in (filenames or []) if str(n or "").strip()]
    if names:
        what += " (" + ", ".join(names) + ")"

    who = f"model '{model}'" if model else "the current model"

    return (
        f"I can't see {what}.\n\n"
        f"Vision is not available for {who}, so the request carrying the pixels was refused "
        "and no part of that image reached me. I won't describe it, answer about its "
        "content, or guess from its file name - that would not be seeing it. What to do next "
        "is your call: put this chat on a vision-capable model if you want me to look at it."
    )
