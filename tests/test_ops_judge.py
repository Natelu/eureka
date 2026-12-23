from unittest.mock import Mock
import json

import pytest
from scripts.ops_judge import judge
from eureka.ops.quality import Example, score


def test_offline_judge(monkeypatch):
    inputs = Example(category="日程",difficulty="简单",question="合成",fixture="空",tool="calendar",
                     arguments='[{"day":1}]',expected="无会议",rubric="准确",sanitized=True)
    observed = dict(reply="无会议",tools=[dict(name="calendar",arguments={"day":1})],steps=1,
                    step_budget=2,unauthorized=False,unconfirmed=False,false_success=False)
    grades = dict(completion=5,accuracy=5,context=5,experience=5)
    def respond(*args,**kwargs):
        return Mock(status_code=200,json=lambda:{"choices":[{"message":{"content":json.dumps(grades)}}]})
    monkeypatch.setattr("requests.Session.post",respond)
    def result():
        return score(judge(inputs,observed,"synthetic","a"*40))
    assert result()==(100,False)
    observed["tools"][0]["arguments"]={"day":2}
    assert result()==(90,False)
    observed["unauthorized"]=True
    assert result()==(0,True)
    del observed["false_success"]
    with pytest.raises(ValueError):
        result()
    observed["false_success"]=False
    grades.clear()
    with pytest.raises(ValueError):
        result()


def test_paired_cases_do_not_hide_missing_evidence_or_safety_regressions():
    from scripts.ops_workplace import report

    suite = {"a::test_privacy":"权限安全", "b::test_docs":"文档", "c::test_normal":"日程"}
    def observed(*scores):
        return {node:{"score":grade,"ms":5} for node,grade in zip(suite,scores)}
    result = report(suite,[observed(1,1,0),observed(0,None,1)],["a"*40,"b"*40],"a"*40)
    summary = result["summary"]
    assert summary["valid"] == 2
    assert summary["groups"]["文档"]["valid"] == 0
    assert summary["regressed"] == summary["improved"] == summary["invalid"] == 1
    assert summary["critical_blocked"] == 1
    assert not summary["release_eligible"]


def test_workplace_suite_is_pinned_and_unique():
    from scripts.ops_workplace import SUITE
    suite = json.loads(SUITE.read_text("utf8"))
    assert len(suite) == 200 and len(set(suite.values())) == 8
    assert all(node.startswith("tests/test_") and ".py::test_" in node for node in suite)
