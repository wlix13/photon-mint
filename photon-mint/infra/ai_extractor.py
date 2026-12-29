import base64
import json
import re
from typing import Protocol

from config import DEFAULT_AI_RECEIPT_MODEL
from domain.receipt import (
    MAX_PROMPT_CHARS,
    ParsedAttachment,
    ParsedEmail,
    WorkspaceReceiptContext,
)

VISION_MODELS = frozenset(
    {
        "@cf/mistralai/mistral-small-3.1-24b-instruct",
        "@cf/meta/llama-4-scout-17b-16e-instruct",
        "@cf/google/gemma-3-12b-it",
    }
)

RECEIPT_JSON_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "type": "object",
        "properties": {
            "is_receipt": {"type": "boolean"},
            "kind": {"type": "string"},
            "merchant": {"type": "string"},
            "amount": {"type": "string"},
            "currency": {"type": "string"},
            "tx_date": {"type": "string"},
            "matched_card_id": {"type": "string"},
            "matched_category_id": {"type": "string"},
            "card_hint_found": {"type": "string"},
            "confidence": {"type": "string"},
            "reason": {"type": "string"},
        },
        "required": [
            "is_receipt",
            "kind",
            "merchant",
            "amount",
            "currency",
            "tx_date",
            "matched_card_id",
            "matched_category_id",
            "card_hint_found",
            "confidence",
            "reason",
        ],
    },
}


_CODE_FENCE_RE = re.compile(r"^```(?:[a-zA-Z0-9_-]+)?\s*(.*?)\s*```$", re.DOTALL)
_MIME_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "application/pdf": (".pdf",),
    "image/png": (".png",),
    "image/jpeg": (".jpg", ".jpeg"),
    "image/webp": (".webp",),
}


def _to_plain_json(value: object) -> object:
    if type(value).__name__ == "JsNull":
        return None
    if hasattr(value, "to_py") and not isinstance(
        value, (dict, list, str, bytes, int, float, bool)
    ):
        return _to_plain_json(value.to_py())
    if isinstance(value, dict):
        return {str(k): _to_plain_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_plain_json(item) for item in value]
    return value


def _strip_code_fence(text: str) -> str:
    stripped = text.strip()
    match = _CODE_FENCE_RE.match(stripped)
    if match:
        return match.group(1).strip()
    return stripped


def _extract_candidate(plain: dict) -> object:
    candidate = plain.get("response")
    if candidate is None:
        choices = plain.get("choices")
        if isinstance(choices, list) and choices:
            first = choices[0]
            if isinstance(first, dict):
                message = first.get("message")
                if isinstance(message, dict):
                    candidate = message.get("content")
    if isinstance(candidate, list):
        parts = [
            str(block.get("text", ""))
            for block in candidate
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        candidate = "\n".join(parts)
    return candidate


def _attachment_name(att: ParsedAttachment, idx: int) -> str:
    exts = _MIME_EXTENSIONS.get(att.mime_type, ())
    canonical = exts[0] if exts else ".bin"
    name = att.filename.strip()
    if not name:
        return f"attachment-{idx}{canonical}"
    if exts and not name.lower().endswith(exts):
        return f"{name}{canonical}"
    return name


def _assemble_text(parsed: ParsedEmail, markdown_parts: list[str]) -> str:
    headers = []
    if parsed.subject:
        headers.append(f"Subject: {parsed.subject}")
    if parsed.email_date is not None:
        headers.append(f"Date: {parsed.email_date.isoformat()}")
    header_text = "\n\n".join(headers)[:MAX_PROMPT_CHARS]
    body_raw = parsed.body_text or ""
    att_raw = "\n\n".join(part for part in markdown_parts if part)

    sep_after_header = 2 if (header_text and (body_raw or att_raw)) else 0
    available = max(0, MAX_PROMPT_CHARS - len(header_text) - sep_after_header)

    if body_raw and att_raw:
        content_budget = max(0, available - 2)
        att_reserve = MAX_PROMPT_CHARS // 2
        att_limit = min(content_budget, max(att_reserve, content_budget - len(body_raw)))
        att_text = att_raw[:att_limit]
        body_text = body_raw[: max(0, content_budget - len(att_text))]
    elif att_raw:
        body_text = ""
        att_text = att_raw[:available]
    else:
        body_text = body_raw[:available]
        att_text = ""

    return "\n\n".join(part for part in (header_text, body_text, att_text) if part)[
        :MAX_PROMPT_CHARS
    ]


class ReceiptExtractor(Protocol):
    async def extract(
        self,
        parsed: ParsedEmail,
        ctx: WorkspaceReceiptContext,
    ) -> dict: ...


def normalize_ai_response(raw: object) -> dict:
    """Extract JSON dict from Workers AI or OpenAI-shaped responses."""

    plain = _to_plain_json(raw)
    if not isinstance(plain, dict):
        raise ValueError("AI response is not an object")

    if isinstance(plain.get("result"), dict):
        plain = plain["result"]

    candidate = _extract_candidate(plain)
    if isinstance(candidate, dict):
        return candidate
    if isinstance(candidate, str):
        parsed = json.loads(_strip_code_fence(candidate))
        if isinstance(parsed, dict):
            return parsed
        raise ValueError("AI JSON content is not an object")
    if "is_receipt" in plain:
        return plain
    if plain.get("error"):
        raise ValueError(f"AI error response: {plain['error']}")
    if plain.get("errors"):
        raise ValueError(f"AI error response: {plain['errors']}")
    raise ValueError("AI response missing structured content")


def build_system_prompt(ctx: WorkspaceReceiptContext) -> str:
    cards_json = json.dumps(ctx.cards, ensure_ascii=False)
    cats_json = json.dumps(ctx.categories, ensure_ascii=False)
    return (
        "Extract a single financial transaction from the email or receipt in English or Russian. "
        "Return strict JSON matching the schema. "
        "If the message is not a receipt, invoice, bank alert, or payment confirmation, "
        "set is_receipt=false and explain in reason (leave amount/currency empty). "
        "kind must be 'expense' or 'income' (no transfers). "
        "amount must be a plain major-unit number string (e.g. '1500.50' or '5.49'). "
        "currency must be a 3-letter ISO 4217 code (e.g. USD, EUR, KZT, RUB). "
        "tx_date must be YYYY-MM-DD or empty string if unknown. "
        "Use empty string '' for unknown matched_card_id or matched_category_id. "
        "card_hint_found should be last 4 digits or bank name found in the receipt. "
        "confidence must be 'high', 'medium', or 'low'. "
        f"Workspace cards: {cards_json}. "
        f"Workspace categories: {cats_json}."
    )


class WorkersAiExtractor:
    def __init__(
        self,
        ai: object,
        model: str = DEFAULT_AI_RECEIPT_MODEL,
        gateway_id: str | None = None,
    ) -> None:
        self.ai = ai
        self.model = model
        self.gateway_id = gateway_id.strip() if gateway_id else None

    async def _convert_to_markdown(
        self,
        attachments: list[ParsedAttachment],
    ) -> tuple[list[str], list[str]]:
        if not attachments:
            return [], []
        from workers import Blob

        items = [
            {
                "name": _attachment_name(att, idx),
                "blob": Blob([att.data], content_type=att.mime_type),
            }
            for idx, att in enumerate(attachments, start=1)
        ]
        result = await self.ai.toMarkdown(items)
        plain = _to_plain_json(result)
        if isinstance(plain, dict) and isinstance(plain.get("result"), list):
            entries = plain["result"]
        elif isinstance(plain, list):
            entries = plain
        else:
            return [], ["toMarkdown returned unexpected shape"]

        markdown_parts: list[str] = []
        errors: list[str] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if entry.get("format") == "markdown":
                text = str(entry.get("data", "")).strip()
                if text:
                    markdown_parts.append(text)
            elif entry.get("format") == "error":
                errors.append(str(entry.get("error", "conversion error")))
        return markdown_parts, errors

    async def extract(
        self,
        parsed: ParsedEmail,
        ctx: WorkspaceReceiptContext,
    ) -> dict:
        use_vision = self.model in VISION_MODELS
        to_md_attachments: list[ParsedAttachment] = []
        vision_images: list[ParsedAttachment] = []
        for att in parsed.attachments:
            if use_vision and att.mime_type.startswith("image/"):
                vision_images.append(att)
            else:
                to_md_attachments.append(att)

        markdown_parts, md_errors = await self._convert_to_markdown(to_md_attachments)
        if md_errors and not markdown_parts and not vision_images:
            raise ValueError("; ".join(md_errors))
        if not parsed.body_text.strip() and not markdown_parts and not vision_images:
            raise ValueError("No extractable content")
        prompt_text = _assemble_text(parsed, markdown_parts)

        system_prompt = build_system_prompt(ctx)
        if use_vision and vision_images:
            content: list[dict] | str = [
                {"type": "text", "text": prompt_text or "Extract receipt JSON."}
            ]
            for att in vision_images:
                encoded = base64.b64encode(att.data).decode("ascii")
                content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{att.mime_type};base64,{encoded}"},
                    }
                )
        else:
            content = prompt_text

        payload = {
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content},
            ],
            "response_format": RECEIPT_JSON_SCHEMA,
        }
        if self.gateway_id:
            raw = await self.ai.run(
                self.model,
                payload,
                {"gateway": {"id": self.gateway_id}},
            )
        else:
            raw = await self.ai.run(self.model, payload)
        return normalize_ai_response(raw)
