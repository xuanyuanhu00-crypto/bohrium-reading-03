"""Read case declarations, fill known result fields and check the final JSON."""

import argparse
import json
from pathlib import Path


CORE = {
    "case_id": None, "status": "string", "status_reason": "string",
    "sources": "array", "uncertainty": "array", "not_reported": "array",
    "change_records": "array",
}
TYPES = {
    "array": (list,), "object": (dict,), "string": (str,),
    "boolean": (bool,), "integer": (int,), "number": (int, float), "null": (type(None),),
}


def load(path):
    with Path(path).open(encoding="utf-8-sig") as handle:
        return json.load(handle, parse_constant=reject_constant)


def reject_constant(value):
    raise ValueError(f"Invalid JSON numeric literal: {value}")


def fields(case):
    contract = case.get("output_contract", case.get("outputContract"))
    if isinstance(contract, dict):
        if isinstance(contract.get("properties"), dict) and (
            contract.get("type") == "object" or set(contract) <= {
                "properties", "required", "additionalProperties", "$schema", "description", "title"}
        ):
            return contract["properties"]
        return contract
    if isinstance(contract, list):
        result = {}
        for item in contract:
            name = item.get("name", item.get("field")) if isinstance(item, dict) else item
            if not isinstance(name, str) or not name or name in result:
                raise ValueError(f"Invalid or duplicated output field: {name!r}")
            result[name] = item if isinstance(item, dict) else None
        return result
    raise ValueError("output_contract must declare named fields")


def matches(value, spec):
    if spec is None:
        return True
    if not isinstance(spec, dict):
        spec = {"type": spec}
    rule = spec.get("type")
    if rule is not None:
        names = rule if isinstance(rule, list) else [rule]
        unknown = [name for name in names if name not in TYPES]
        if unknown:
            raise ValueError("Unknown declared type: " + ", ".join(map(str, unknown)))
        types = tuple(TYPES[name] for name in names)
        types = tuple(item for group in types for item in group)
        if type(value) not in types:
            return False
    if "enum" in spec and not any(
        type(value) is type(option) and value == option for option in spec["enum"]
    ):
        return False
    if "required" in spec:
        if not isinstance(value, dict) or any(name not in value for name in spec["required"]):
            return False
    if isinstance(value, dict):
        for name, nested in spec.get("properties", {}).items():
            if name in value and not matches(value[name], nested):
                return False
    if isinstance(value, list):
        if "items" in spec and any(not matches(item, spec["items"]) for item in value):
            return False
        if len(value) < spec.get("minItems", 0) or len(value) > spec.get("maxItems", len(value)):
            return False
    if isinstance(value, str) and not (spec.get("minLength", 0) <= len(value) <= spec.get("maxLength", len(value))):
        return False
    if type(value) in (int, float):
        if value < spec.get("minimum", value) or value > spec.get("maximum", value):
            return False
    return True


def align_status(status, spec):
    if matches(status, spec):
        return status
    options = {
        "success": ("succeeded", "completed", "ok"),
        "partial": ("partially_completed",),
        "failed": ("failure", "error", "unable_to_determine", "cannot_judge"),
        "cannot_judge": ("unable_to_determine", "failed"),
    }
    return next((candidate for candidate in options.get(status, ()) if matches(candidate, spec)), status)


def complete(case, result, supplied=None):
    declared = fields(case)
    values = supplied or {}
    unknown = values.keys() - declared.keys()
    if unknown:
        raise ValueError("Unrecognized case fields: " + ", ".join(sorted(unknown)))
    result.update({name: value for name, value in values.items() if name not in CORE})
    pending = []
    for name, spec in declared.items():
        if name in CORE:
            continue
        if name not in result:
            result[name] = None
        if not matches(result[name], spec) or (result[name] is None and name not in values):
            pending.append(name)
    original = result["status"]
    if pending:
        names = ", ".join(pending)
        reason = f"案例字段待补或类型不符：{names}"
        result["uncertainty"].append({"fields": pending, "reason": reason})
        result["status_reason"] = "。".join(filter(None, (result["status_reason"], reason)))
        if original in {"success", "succeeded", "completed", "ok"}:
            result["status"] = "partial"
    result["status"] = align_status(result["status"], declared.get("status"))
    if result["status"] != original:
        result["change_records"].append({"field": "status", "from": original, "to": result["status"],
                                         "reason": "按案例字段完整性和声明状态调整"})
    priority = ("case_id", "status", "status_reason", *(name for name in declared if name not in CORE), *CORE)
    return {name: result[name] for name in dict.fromkeys((*priority, *result)) if name in result}


def validate(case, result):
    expected = case["case_id"]
    errors = []
    if result.get("case_id") != expected:
        errors.append("case_id differs from input")
    declared = fields(case)
    for name in CORE.keys() | declared.keys():
        if name not in result:
            errors.append(f"missing field: {name}")
        elif not matches(result[name], CORE.get(name)) or not matches(result[name], declared.get(name)):
            errors.append(f"field value does not match the declared type or enum: {name}")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", type=Path)
    parser.add_argument("result", type=Path)
    args = parser.parse_args()
    try:
        errors = validate(load(args.case), load(args.result))
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.exit(2, f"Cannot read case or result: {error}\n")
    if errors:
        parser.exit(1, "\n".join(errors) + "\n")
    print("Case ID, field names, declared types and enums checked.")


if __name__ == "__main__":
    main()
