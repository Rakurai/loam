"""Translate adapter discovery into flat, independently reusable questions."""

from typing import Any

from .models import Question

Object = dict[str, Any]
_FIELDS = {"text", "min", "max", "choices"}


class ParameterError(ValueError):
    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


def identify(methods: list[Object], question: Question) -> tuple[str, Object, str] | None:
    """Recover editor grouping without storing an instance identity."""
    for method in methods:
        for output in method["outputs"]:
            if (
                output["method"] != question.method
                or output.get("measurement") != question.measurement
            ):
                continue
            names = {p["name"] for p in method["parameters"]}
            if question.measurement is None and (
                output["type"] != question.type or ("choices" in names) != bool(question.choices)
            ):
                continue
            params = dict(question.parameters)
            for p in method["parameters"]:
                key = p["name"]
                value = getattr(question, key) if key in _FIELDS else params.get(key)
                if value is not None:
                    params[key] = value
                elif "default" in p:
                    params[key] = p["default"]
            return method["name"], params, output["id"]
    return None


def _valid(kind: str, value: Any) -> bool:
    if kind == "choices":
        return (
            isinstance(value, list)
            and len(value) >= 2
            and all(_valid("text", item) for item in value)
            and len(set(value)) == len(value)
        )
    if kind == "reference" and isinstance(value, dict):
        return value.get("location") in ("external", "project") and _valid(
            "text", value.get("path")
        )
    if kind in ("text", "reference"):
        return isinstance(value, str) and bool(value.strip())
    return type(value) in {"integer": (int,), "number": (float, int), "boolean": (bool,)}[kind]


def author_question(
    methods: list[Object], name: str, parameters: Object, output: str, question_id: str
) -> Question:
    method = next((m for m in methods if m["name"] == name), None)
    if not method:
        raise ParameterError("method", "Unknown method")
    template = next((o for o in method["outputs"] if o["id"] == output), None)
    if not template:
        raise ParameterError("output", f"Unknown output for {name}")
    fields: Object = dict(template, id=question_id, scope=method["scope"], parameters={})
    specs = {p["name"]: p for p in method["parameters"]}
    for key in parameters.keys() - specs.keys():
        raise ParameterError(f"parameters.{key}", f"Unknown parameter for {name}")
    for key, spec in specs.items():
        path = key if key in _FIELDS else f"parameters.{key}"
        if key not in parameters and "default" not in spec:
            if spec["required"]:
                raise ParameterError(path, f"{name} requires {key}")
            continue
        value = parameters.get(key, spec.get("default"))
        if not _valid(spec["type"], value):
            raise ParameterError(path, f"Invalid {spec['type']} for {key}")
        (fields if key in _FIELDS else fields["parameters"])[key] = value
    result = Question.model_validate(fields)
    if result.min is not None and result.max is not None and result.min > result.max:
        raise ParameterError("min", "Minimum exceeds maximum")
    return result


def effective_question(methods: list[Object], q: Question) -> Question:
    found = identify(methods, q)
    if found is None:
        if any(
            q.measurement == m["name"]
            or (q.measurement and any(q.measurement == o.get("measurement") for o in m["outputs"]))
            for m in methods
        ):
            raise ParameterError("measurement", "Select a registered output of this method")
        return q
    for key in q.parameters.keys() & _FIELDS:
        raise ParameterError(f"parameters.{key}", f"Use the question field {key}")
    name, params, output = found
    expected = author_question(methods, name, params, output, q.id)
    for key in ("scope", "type", "unit", "min", "max", "choices"):
        value = getattr(q, key)
        if value is not None and value != getattr(expected, key):
            raise ParameterError(key, f"Incompatible with {name}.{output}")
    return expected.model_copy(update={"text": q.text})


def authoring_schema(methods: list[Object]) -> Object:
    """Properties shared by authoring tools. Each caller resolves its own reference labels."""
    params: Object = {}
    for method in methods:
        for spec in method["parameters"]:
            kind = spec["type"]
            params[spec["name"]] = (
                {"type": "array", "items": {"type": "string"}, "minItems": 2, "uniqueItems": True}
                if kind == "choices"
                else {"type": "string" if kind in ("text", "reference") else kind}
            )
    predicate = {
        "type": "object",
        "required": ["op", "value"],
        "additionalProperties": False,
        "properties": {
            "op": {"enum": ["eq", "ne", "lt", "le", "gt", "ge"]},
            "value": {"type": ["boolean", "number", "string"]},
        },
    }
    summary = {
        "type": "object",
        "required": ["operation"],
        "additionalProperties": False,
        "properties": {
            "operation": {"enum": ["count", "range", "median", "fraction"]},
            "predicate": predicate,
        },
    }
    return {
        "method": {"enum": [m["name"] for m in methods]},
        "output": {"enum": sorted({o["id"] for m in methods for o in m["outputs"]})},
        "parameters": {"type": "object", "properties": params, "additionalProperties": False},
        "summaries": {"type": "array", "items": summary},
    }


def authoring_description(methods: list[Object]) -> str:
    lines = [
        "Count available answers. Median and range require numbers. Fraction requires a predicate (Boolean defaults to eq true). Only numbers support ordering. Use reference labels."
    ]
    for m in methods:
        params = ", ".join(
            p["name"]
            + ":"
            + p["type"]
            + ("=" + str(p["default"]) if "default" in p else "" if p["required"] else "?")
            for p in m["parameters"]
        )
        outputs = ", ".join(
            o["id"] + ":" + o["type"] + (" " + o["unit"] if o.get("unit") else "")
            for o in m["outputs"]
        )
        lines.append(f"{m['name']}({params}) [{m['scope']}] {m['description']} -> {outputs}")
    return "\n".join(lines)
