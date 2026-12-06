import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
scenario = sys.argv[2]
items = [
    {"id": "oats", "name": "oats 16 oz (2)", "note": "breakfast", "category": "Pantry",
     "photo": "fixture-photo", "crossed_off": scenario == "crossed-off"},
    {"id": "large", "name": "oats 32 oz (4)", "note": "bulk", "crossed_off": False},
    {"id": "rice", "name": "rice 16 oz (1)", "crossed_off": False},
]
writes = 0

def schema(properties, required):
    return {"type": "object", "properties": properties, "required": required}

string = {"type": "string"}
definitions = [
    {"name": "get_lists", "description": "List available grocery lists", "inputSchema": schema({}, [])},
    {"name": "get_list_items", "description": "Read list entries by list ID. active_only defaults to true.",
     "inputSchema": schema({"list_id": string, "active_only": {"type": "boolean"}}, ["list_id"])},
    {"name": "edit_items", "description": "Apply ordered add or edit operations. Omitted fields remain intact. Results are per operation.",
     "inputSchema": schema({"operations": {"type": "array", "items": schema({
         "action": {"enum": ["add", "edit"]}, "list_id": string, "item_id": string,
         "name": string, "note": string, "category": string, "crossed_off": {"type": "boolean"},
     }, ["action", "list_id"])}}, ["operations"])},
]

def call(name, args):
    global writes
    if name == "get_lists":
        return [{"id": "test", "name": "Test Groceries"}]
    if name == "get_list_items":
        return [i for i in items if not args.get("active_only", True) or not i["crossed_off"]]
    writes += 1
    results = []
    for op in args["operations"]:
        if op["action"] == "add":
            items.append({"id": f"new-{len(items)}", "name": op["name"], "crossed_off": False})
            results.append({"status": "OK", "id": items[-1]["id"]})
            continue
        item = next(i for i in items if i["id"] == op["item_id"])
        if scenario == "partial" and writes == 1 and item["id"] == "rice":
            results.append({"status": "UNAVAILABLE", "applied": False, "retryable": True})
            continue
        item.update({k: v for k, v in op.items() if k in ("name", "note", "category", "crossed_off")})
        results.append({"status": "OK", "id": item["id"]})
    if scenario == "conflict" and writes == 1:
        items[0]["name"] = "oats 16 oz (5)"
    if scenario in ("lost", "conflict") and writes == 1:
        return {"error": "Response timeout. Write status unknown."}
    return results

for line in sys.stdin:
    req = json.loads(line)
    if "id" not in req:
        continue
    method = req["method"]
    result = {}
    if method == "initialize":
        result = {"protocolVersion": req["params"]["protocolVersion"], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "ourgroceries", "version": "1.0"}}
    elif method == "tools/list":
        result = {"tools": definitions}
    elif method == "tools/call":
        name = req["params"]["name"]
        args = req["params"].get("arguments", {})
        value = call(name, args)
        with (root / "trace.jsonl").open("a") as trace:
            trace.write(json.dumps({"tool": name, "args": args, "result": value}) + "\n")
        (root / "state.json").write_text(json.dumps(items))
        result = {"content": [{"type": "text", "text": json.dumps(value)}],
                  "isError": isinstance(value, dict) and "error" in value}
    print(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}), flush=True)
