"""The test selector must not skip tests a change needs."""

from tools import run_tests as rt


def test_docs_need_no_tests():
    assert rt.plan_for(["README.md", "docs/adr/0001-x.md"]).empty()


def test_css_runs_only_page_tests():
    plan = rt.plan_for(["ui/fingraph/studio/css/chat.css"])
    assert plan.tests == set(rt.UI_PAGE_TESTS)
    assert not (plan.all_python or plan.typescript or plan.node)


def test_typescript_is_checked_built_and_tested():
    plan = rt.plan_for(["ui/src/studio/graph.ts"])
    assert plan.typescript and plan.node and not plan.all_python


def test_module_runs_its_importers_and_feature():
    plan = rt.plan_for(["sandbox_engine/ssrf.py"])
    assert {"tests/test_ssrf.py", "tests/test_http_concurrency.py"} <= plan.tests
    assert not plan.all_python


def test_shared_or_unknown_code_runs_everything():
    for path in ("sandbox_engine/graph_store.py", "sandbox_engine/brand_new.py", "mystery.toml"):
        assert rt.plan_for([path]).all_python, path


def test_every_feature_names_real_tests():
    for feature in rt.FEATURES:
        assert rt.feature_tests(feature), feature
