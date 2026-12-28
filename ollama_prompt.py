"""Ollama Cloud transport for a separate copy of the Model Jutsu Prompt Maker."""
import asyncio
import base64
import io as buffers
import json
import os
import secrets
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from threading import Lock

import numpy as np
from aiohttp import web
from server import PromptServer
from PIL import Image
from comfy_api.latest import io, ui

from . import ollama_credentials as credentials
from .nodes import ModelJutsuPlan, clips
from .writer import Writer, WRITER_SAMPLING, check_names


# Only a single-use ticket goes through the prompt queue and its history.
_TICKETS = {}
_LOCK = Lock()


def _take(ticket):
    with _LOCK:
        return _TICKETS.pop(ticket, None)


def _local(request):
    # Never make the Windows user's credentials available to network clients.
    host = request.host.lower()
    origin = request.headers.get("Origin")
    try:
        hostname = urlsplit("//" + host).hostname
    except ValueError:
        return False
    return (request.remote in {"127.0.0.1", "::1", "::ffff:127.0.0.1"}
            and hostname in {"localhost", "127.0.0.1", "::1"}
            and (not origin or origin.lower() == f"{request.scheme}://{host}"))


def _validate_key(key):
    if not isinstance(key, str) or not 1 <= len(key) <= 1024 or not key.isascii() or not key.isprintable() or key.isspace():
        raise web.HTTPBadRequest(text="Invalid Ollama API key format.")
    return key


async def _body(request):
    if request.content_type != "application/json":
        raise web.HTTPUnsupportedMediaType()
    try:
        data = await request.json()
    except ValueError:
        raise web.HTTPBadRequest() from None
    if not isinstance(data, dict):
        raise web.HTTPBadRequest()
    return data


def _reply(**data):
    return web.json_response(data, headers={"Cache-Control": "no-store"})


def _storage_error():
    return web.HTTPServiceUnavailable(text="Windows Credential Manager unavailable. Enter a session key.")


@PromptServer.instance.routes.post("/modeljutsu/ollama/credential")
async def _credential(request):
    if not _local(request):
        raise web.HTTPForbidden()
    data = await _body(request)
    action = data.get("action")
    if action not in ("status", "save", "clear"):
        raise web.HTTPBadRequest()
    if action != "status" and not credentials.AVAILABLE:
        raise _storage_error()
    try:
        if action == "save":
            credentials.save_key(_validate_key(data.get("key")))
        elif action == "clear":
            credentials.clear_key()
        saved = bool(credentials.read_key())
    except (OSError, ValueError):
        raise _storage_error() from None
    return _reply(available=credentials.AVAILABLE, saved=saved,
                  environment=bool(os.environ.get("OLLAMA_API_KEY", "").strip()))


@PromptServer.instance.routes.post("/modeljutsu/ollama/key")
async def _issue_ticket(request):
    data = await _body(request)
    key = data.get("key")
    if not key and data.get("use_saved") is True:
        if not _local(request):
            raise web.HTTPForbidden()
        try:
            key = credentials.read_key() or os.environ.get("OLLAMA_API_KEY", "").strip()
        except (OSError, ValueError):
            raise _storage_error() from None
        if not key:
            raise web.HTTPBadRequest(text="Enter an Ollama API key on the node.")
    key = _validate_key(key)
    ticket = secrets.token_urlsafe(32)
    with _LOCK:
        if len(_TICKETS) >= 256:
            raise web.HTTPTooManyRequests()
        _TICKETS[ticket] = key
    asyncio.get_running_loop().call_later(3600, _take, ticket)
    return _reply(ticket=ticket)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        # Never forward the API key or reference images to another location.
        return None


def _png(image):
    pixels = image[0].detach().float().clamp(0, 1).cpu().numpy()
    data = buffers.BytesIO()
    Image.fromarray(np.rint(pixels * 255).astype(np.uint8)).save(data, format="PNG")
    return base64.b64encode(data.getvalue()).decode("ascii")


def _chat(key, model, user, images, max_length, thinking, seed, system):
    options = {"num_predict": max_length, "seed": seed}
    if WRITER_SAMPLING["sampling_mode"] == "off":
        options["temperature"] = 0
    else:
        for name in ("temperature", "top_k", "top_p", "min_p", "presence_penalty"):
            if name in WRITER_SAMPLING:
                options[name] = WRITER_SAMPLING[name]
        options["repeat_penalty"] = WRITER_SAMPLING["repetition_penalty"]

    # Preserve the writer's exact system and user messages and image ordering.
    payload = {
        "model": model,
        "stream": False,
        "think": thinking,
        "options": options,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user, "images": [_png(image) for image in images]},
        ],
    }
    request = urllib.request.Request(
        "https://ollama.com/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=300) as response:
            result = json.load(response)
    except urllib.error.HTTPError as error:
        error.close()
        reason = {
            400: "Check that the model supports multiple images and the requested thinking mode.",
            401: "Check the Ollama API key on the node.",
            403: "Check the API key and cloud model access.",
            404: "Check the Ollama Cloud model name.",
            413: "The images exceed the request size limit. Try a shorter clip.",
            429: "Check your Ollama usage limit or try again later.",
        }.get(error.code, "Check Ollama Cloud availability.")
        raise RuntimeError(f"Ollama Cloud HTTP {error.code}. {reason}") from None
    except (OSError, ValueError) as error:
        raise RuntimeError(f"Ollama Cloud request failed ({type(error).__name__}).") from None
    message = result.get("message") if isinstance(result, dict) else None
    text = message.get("content") if isinstance(message, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise RuntimeError("Ollama Cloud returned no text. Check the vision model and response limit.")
    return text, ""


def _cloud_writer(model, key):
    class OllamaWriter(Writer):
        @staticmethod
        def _generate(clip, user, images, max_length, thinking, seed, system):
            return _chat(key, clip, user, images, max_length, thinking, seed, system)

        @classmethod
        def _fresh_writer(cls, report, hidden):
            # The original recovery path reloads a local CLIP. Cloud calls are stateless.
            report.append("Retrying the Ollama Cloud writer.")
            return model

    return OllamaWriter


class ModelJutsuPlanOllama(ModelJutsuPlan):
    @classmethod
    def define_schema(cls):
        schema = ModelJutsuPlan.define_schema()
        schema.node_id = "ModelJutsuPlanOllama"
        schema.display_name = "Prompt Maker H3 Ollama"
        schema.description = ("Writes H3 prompts with an Ollama Cloud vision model. Sends photos, sampled frames, "
                              "instructions and any transcript to Ollama. H3 rendering stays local.")
        schema.inputs = [item for item in schema.inputs if item.id != "writer"]
        schema.inputs.append(io.String.Input(
            "cloud_model", default="gemma4:31b-cloud",
            tooltip="Ollama Cloud model name. Choose a model that accepts text and images."))
        schema.inputs.append(io.Custom("MODELJUTSU_OLLAMA_KEY").Input(
            "api_key", optional=True, extra_dict={"socketless": True},
            tooltip="Use a session key, a saved Windows credential or OLLAMA_API_KEY. Keys stay out of workflow files."))
        return schema

    @classmethod
    def check_lazy_status(cls, **kwargs):
        return []

    @classmethod
    def execute(cls, video, characters, prompt_maker, text, size, seconds, cloud_model, api_key=None) -> io.NodeOutput:
        if not prompt_maker:
            return ModelJutsuPlan.execute.__func__(cls, video, characters, False, text, size, seconds)

        # Hosted Ollama expects gemma4:31b for the CLI tag gemma4:31b-cloud.
        model = cloud_model.strip().removesuffix(":cloud")
        if ":" in model:
            model = model.removesuffix("-cloud")
        if not model:
            raise ValueError("Enter an Ollama Cloud model name. Choose a model that accepts text and images.")
        key = _take(api_key)
        if not key:
            raise ValueError("Enter the Ollama API key on Prompt Maker H3 Ollama and run again.")
        sentence = check_names(text, characters["people"])
        src = clips.read(video, size, seconds)
        prompt, cuts, report = _cloud_writer(model, key).write(
            cls.hidden, characters=characters, source=src.frames, audio=src.audio,
            instruction=sentence, own_prompt="", writer=model)
        if len(src.frames) >= clips.MAX_FRAMES:
            report.insert(0, "ONLY THE FIRST 2 MINUTES 29 SECONDS ARE USED: that is the longest clip.")
        if characters.get("big_face_off"):
            report.insert(0, characters["big_face_off"])
        return io.NodeOutput({"source": src, "prompt": prompt, "characters": characters, "cuts": cuts}, prompt,
                             ui=ui.PreviewText("\n".join(report) + "\n\n" + prompt))
