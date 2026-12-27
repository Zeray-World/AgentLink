from runner import TOOLS

TOOL_LABELS = dict(TOOLS, mode_request="权限修改申请")


def describe(c):
    spec = c["spec"]
    meta = f"{TOOL_LABELS.get(spec['tool'], spec['tool'])}   /   {c['state']}   /   {c['id']}"
    if spec["tool"] == "mode_request":
        from session import MODE_LABELS

        meta += (
            f"\n申请切换为  {MODE_LABELS.get(spec.get('mode'), spec.get('mode'))}"
            + f"\n申请原因    {spec.get('reason', '')}"
        )
    if spec["tool"] == "exec":
        meta += "\n审核    " + (
            "B 已批准本次执行"
            if c.get("approved")
            else ("未执行" if "result" in c else "等待 B 审核")
        )
    if "directory" in spec:
        meta += "\n目录    " + spec["directory"]
    if "command" in spec:
        meta += (
            f"\n环境    {spec.get('shell', 'auto')}   ·   超时 {spec.get('timeout', 120)} 秒\n\n"
            + spec["command"]
        )
    if "result" in c:
        r = c["result"]
        meta += "\n\n── 执行结果 ──\n"
        if "output" in r:
            meta += f"退出码  {r.get('exit_code')}\n" + str(r["output"])
        elif "entries" in r and isinstance(r["entries"], list):
            meta += "\n".join(str(x) for x in r["entries"]) + (
                "\n… 已截断" if r.get("truncated") else ""
            )
        else:
            meta += "\n".join(f"{key}    {val}" for key, val in r.items())
        if c["notes"]:
            meta += "\n\n随结果插话\n" + "\n".join(c["notes"])
    return meta
