"""Translations for admin UI strings only. Never translate player or catalog data."""
import json
from pathlib import Path

from flask import request

LANGUAGES = {"zh-CN": "简体中文", "en": "English", "vi": "Tiếng Việt"}
CATALOGS = {
    lang: json.loads(Path(__file__).with_name(f"{lang}.json").read_text(encoding="utf-8"))
    for lang in ("en", "vi")
}


def admin_language():
    lang = request.cookies.get("arclight_lang")
    return lang if lang in LANGUAGES else "zh-CN"


def tr(message):
    return CATALOGS.get(admin_language(), {}).get(message, message)
