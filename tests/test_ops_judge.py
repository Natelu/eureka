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
