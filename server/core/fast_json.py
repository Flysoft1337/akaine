from __future__ import annotations

from typing import Any

from flask.json.provider import DefaultJSONProvider

try:
    import orjson
except ImportError:  # pragma: no cover
    orjson = None


class OrjsonProvider(DefaultJSONProvider):
    """High-throughput Flask JSON provider backed by orjson."""

    def dumps(self, obj: Any, **kwargs: Any) -> str:
        if orjson is None:
            return super().dumps(obj, **kwargs)
        option = orjson.OPT_NON_STR_KEYS
        if kwargs.get("sort_keys"):
            option |= orjson.OPT_SORT_KEYS
        return orjson.dumps(obj, default=self.default, option=option).decode("utf-8")

    def loads(self, s: str | bytes, **kwargs: Any) -> Any:
        if orjson is None:
            return super().loads(s, **kwargs)
        return orjson.loads(s)

    def response(self, *args: Any, **kwargs: Any):
        if orjson is None:
            return super().response(*args, **kwargs)
        obj = self._prepare_response_obj(args, kwargs)
        payload = orjson.dumps(obj, default=self.default, option=orjson.OPT_NON_STR_KEYS)
        return self._app.response_class(payload, mimetype=self.mimetype)


def install_fast_json(app) -> bool:
    if orjson is None:
        return False
    app.json = OrjsonProvider(app)
    return True
