from app.modules.agent.routing import KnowledgeScopeRouter, ScopeDescriptor


def test_router_selects_matching_scopes_from_permission_trimmed_catalog():
    router = KnowledgeScopeRouter(max_scopes=2, hash_space=65_536)
    route = router.route(
        question="研发项目什么时候交付？",
        allowed_scopes=(
            ScopeDescriptor("folder-project", "研发项目"),
            ScopeDescriptor("folder-hr", "人力制度"),
        ),
    )

    assert [item.folder_id for item in route.selected] == ["folder-project"]
    assert route.fallback_used is False


def test_router_uses_bounded_fallback_without_inventing_scopes():
    router = KnowledgeScopeRouter(max_scopes=2, hash_space=65_536)
    allowed = (
        ScopeDescriptor("folder-c", "研发"),
        ScopeDescriptor("folder-a", "财务"),
        ScopeDescriptor("folder-b", "行政"),
    )
    route = router.route(question="完全无关的问题", allowed_scopes=allowed)

    assert route.fallback_used is True
    assert len(route.selected) == 2
    assert set(route.selected).issubset(set(allowed))


def test_router_with_no_allowed_scope_returns_no_route():
    route = KnowledgeScopeRouter(max_scopes=5).route(
        question="问题",
        allowed_scopes=(),
    )
    assert route.selected == ()
