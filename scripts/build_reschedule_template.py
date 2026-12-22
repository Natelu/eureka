"""Adapt a DingTalk form builder export for the private reschedule card.

Usage: python scripts/build_reschedule_template.py source.json reschedule.json
Base design: https://github.com/soimy/openclaw-channel-dingtalk/blob/main/docs/assets/dingtalk-ask-user-card-template.json
Retain the source license when distributing the generated file.
"""
from copy import deepcopy
import json
from pathlib import Path
import re
import sys


def build(export):
    editor = json.loads(export["editorData"])
    root, = editor["schema"]["componentsTree"]
    form, = [child for child in root["children"] if child["componentName"] == "Form"]
    submit, cancel = form["children"]
    if (cancel["props"]["params"][0]["name"] != "user_cancel"
            or cancel["props"]["actionId"]["content"] != "${question_id}"
            or not form["props"]["customSubmitEvent"]):
        raise ValueError("unexpected form action contract")
    # A background tap must not compete with a form action.
    root["props"].update(enableClickEvent=False, events=[])
    submit["props"]["text"]["content"] = "确定"
    reset = deepcopy(cancel)
    reset["id"] = "node_eureka_reset_time"
    reset["props"]["text"]["content"] = "重置"
    reset["props"]["params"][0].update(
        type="variable", variable="reset_time", value="", name="reset_time", variableType="global",
    )
    form["children"] = [submit, reset, cancel]
    editor["variableList"].append({
        "name": "reset_time", "id": "reset_time", "type": "string", "private": False,
        "description": "本次换时间卡的重置凭据", "editorVarType": "variables",
    })
    editor["mockData"]["cardData"] = {
        "question_id": "preview", "question_title": "请选择新的会议时间",
        "question_desc": "自选时间优先。选好后点卡片底部「确定」。",
        "reset_time": "preview", "card_status": "pending", "form_btn_text": "待确认",
        "form": {"fields": [
            {"name": "selected_items", "type": "SELECT", "label": "推荐空闲时段（单选）",
             "required": False, "options": [{"value": "preview", "text": "周二 15:00–16:00"}]},
            {"name": "custom_time", "type": "DATETIME", "label": "自选时间（优先）", "required": False},
        ]},
    }
    # The supplied widgetInfo is a legacy fallback for clients without Form support.
    fallback = re.sub(r'(?m)^  onTap="[^"\n]*">', "  >", export["widgetInfo"], count=1)
    return {**export, "editorData": json.dumps(editor, ensure_ascii=False), "widgetInfo": fallback}


if __name__ == "__main__":
    source, target = map(Path, sys.argv[1:])
    with target.open("x", encoding="utf-8") as out:
        json.dump(build(json.loads(source.read_text(encoding="utf-8-sig"))), out, ensure_ascii=False, indent=2)
