"""Qwen3.5-9B via the vLLM OpenAI-compatible API: answers and vision OCR."""
import base64
import io
from collections.abc import Iterator

from openai import OpenAI
from PIL import Image

NO_THINKING = {"chat_template_kwargs": {"enable_thinking": False}}

VISION_OCR_PROMPT = (
    "Transcribe all text in this document image exactly as written, in reading order. "
    "Keep the original language (Arabic or English). Represent tables as Markdown tables. "
    "Output only the transcribed text, with no commentary.")


class LLM:
    def __init__(self, base_url: str, api_key: str, model: str, timeout: int):
        self.client = OpenAI(base_url=base_url, api_key=api_key or "none", timeout=timeout)
        self.model = model

    def ping(self) -> None:
        self.client.models.list()

    def vision_ocr(self, img: Image.Image, max_side: int = 1600) -> str:
        img = img.convert("RGB")
        img.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
        resp = self.client.chat.completions.create(
            model=self.model, temperature=0, max_tokens=4096, extra_body=NO_THINKING,
            messages=[{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": url}},
                {"type": "text", "text": VISION_OCR_PROMPT}]}])
        return (resp.choices[0].message.content or "").strip()

    def stream(self, messages: list[dict], max_tokens: int) -> Iterator[str]:
        stream = self.client.chat.completions.create(
            model=self.model, messages=messages, stream=True, temperature=0.2,
            max_tokens=max_tokens, extra_body=NO_THINKING)
        for chunk in stream:
            if chunk.choices and chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content
