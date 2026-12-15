from eureka.tasks.agent_policy import resolve_verified_group


def test_resolve_verified_group_opaque_ref_and_collision_guard():
    groups = {
        "G1": ["cid-1", "测试群", "2人"],
        "G2": ["cid-2", "项目群", "5人"],
    }
    assert resolve_verified_group(groups, "G1") == ("cid-1", "测试群")
    assert resolve_verified_group(groups, "G2 · 项目群") == ("cid-2", "项目群")
    assert resolve_verified_group(groups, "项目群") == ("cid-2", "项目群")
    assert resolve_verified_group(groups, "不存在的群") == (None, "不存在的群")

    # Duplicate titles must fail closed (never pick by insertion order)
    dup = {
        "G1": ["cid-1", "测试群", "2人"],
        "G2": ["cid-2", "测试群", "8人"],
    }
    assert resolve_verified_group(dup, "测试群") == (None, "")
    assert resolve_verified_group(dup, "G2") == ("cid-2", "测试群")
