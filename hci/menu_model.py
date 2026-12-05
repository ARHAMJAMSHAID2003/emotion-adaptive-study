"""Ask a local Ollama model for a bounded menu presentation."""

import json
from urllib.request import Request, urlopen

from pydantic import BaseModel, ConfigDict, Field

from .config import ConfigError


class MenuView(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    columns: int = Field(ge=1, le=2, description="Columns of options in each open dropdown")
    font_px: int = Field(ge=14, le=20, description="Dropdown label font size in pixels")
    padding_y_px: int = Field(ge=7, le=18, description="Vertical padding per option in pixels")


def generate_view(settings, site, emotion, previous=None):
    schema = MenuView.model_json_schema()
    context = {"assigned_emotion": emotion, "site": site["name"],
               "options_per_menu": [len(s["pages"]) for s in site["sections"]]}
    prompt = ("Design a dropdown menu for a participant navigating in this emotional condition. "
              "Choose the layout, type size and spacing to balance scanning effort, visual density "
              "and ease of selecting a target. Respond with a JSON object matching the schema.\n"
              f"Context: {json.dumps(context)}\nSchema: {json.dumps(schema)}")
    if previous:
        prompt += (f"\nThe preceding condition used {json.dumps(previous)}. "
                   "Design a distinct presentation for the new condition. Choose which settings to change.")
    payload = {"model": settings["model"], "prompt": prompt, "format": schema,
               "stream": False, "options": {"temperature": 0}}
    request = Request(settings["url"], data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=settings["timeout_seconds"]) as response:
            result = json.load(response)
        view = MenuView.model_validate_json(result["response"]).model_dump()
        if previous and view == previous["view"]:
            raise ValueError("the model returned identical menus for both conditions")
        return view
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ConfigError(f"Could not generate a menu with {settings['model']}: {exc}. "
                          "Check the Ollama service, installed model and menu_model settings.") from exc


def generate_plan(settings, site, blocks):
    views = []
    previous = None
    for block in blocks:
        emotion = block["emotion"]
        view = generate_view(settings, site, emotion, previous)
        views.append(view)
        previous = {"emotion": emotion, "view": view}
    return {"model": settings["model"], "views": views}
