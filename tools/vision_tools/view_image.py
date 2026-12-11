"""View image function - returns image path for vision model"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "view_image",
        "description": (
            "SEE an image yourself (vision) - USE THIS by default whenever you need to "
            "look at, describe or inspect an image, screenshot, diagram or photo.\n"
            "This is the tool for EVERY visual question: 'what is on this image', 'what "
            "do you see', 'describe it', 'is it correct', reading a UI, a chart or a "
            "photo. The pixels are returned to you, so you answer from what you see.\n"
            "Do NOT use transcribe_image to look at an image - that one only OCRs text "
            "and cannot describe anything."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": "Image path inside working_root ('shot.png')."
                }
            },
            "required": ["filename"]
        }
    }
}

import logging
import base64

from ..utils import find_file, is_image_file, locate_scratch_image

logger = logging.getLogger("COOLEMS.Tools.Vision")

def view_image(filename: str) -> dict:
    """Load an image and return a dict with image_base64 for vision model.
    The agentic loop checks for image_base64 in the result and sends it
    to Ollama via the 'images' key in the message, enabling true vision.

    Args:
        filename: Image file name. Can include relative folder path (e.g. 'screenshot.png' or 'images/screenshot.png').
                  File is searched for inside working_root using find_file().
    """
    logger.info(f"[VISION] Loading image: {filename}")
    
    filepath = find_file(filename)
    if not filepath:
        # SCRATCH FALLBACK (2026-11-09): a bare image name usually lives in
        # .temp/images or .temp/screenshots now, not at the working_root root.
        filepath = locate_scratch_image(filename)
    if not filepath:
        return {"status": "error",
            "message": f"Image file not found: {filename}"}
    
    if not is_image_file(filepath):
        return {"status": "error",
            "message": f"File is not an image: {filename}"}
    
    try:
        with open(filepath, 'rb') as f:
            image_data = base64.b64encode(f.read()).decode('utf-8')
        
        # Return dict with image_base64 so agentic loop sends it via 'images' key
        return {
            "image_base64": image_data,
            "file_path": filepath,
            "filename": filename,
        }
        
    except Exception as e:
        return {"status": "error",
            "message": f"Could not read image file: {str(e)}"}
