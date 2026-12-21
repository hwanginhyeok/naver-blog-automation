from __future__ import annotations

from naver_blog_automation.verify import CALCULATORS, check_post


def test_valid_post_passes(cfg_factory, make_post):
    result = check_post(make_post(), cfg_factory())
    assert result.passed is True
    assert result.reasons == []


def test_schema_failures(cfg_factory, make_post):
    cfg = cfg_factory()
    assert check_post({}, cfg).passed is False
    assert check_post("not a dict", cfg).reasons == ["schema:not_object"]
    post = make_post()
    post.pop("title")
    result = check_post(post, cfg)
    assert result.passed is False
    assert result.reasons[0].startswith("schema:")

    bad_type = make_post(blocks=[{"type": "widget", "text": "x"}])
    result = check_post(bad_type, cfg)
    assert result.passed is False
    assert any(reason.startswith("schema:") for reason in result.reasons)


def test_official_url_check(cfg_factory, make_post):
    cfg = cfg_factory()
    post = make_post(sources=[{"title": "non official", "url": "https://example.com/news"}])
    result = check_post(post, cfg)
    assert result.passed is False
    assert "non_official_url:https://example.com/news" in result.reasons
    ok = make_post(sources=[{"title": "korea", "url": "https://www.korea.kr/news"}])
    assert check_post(ok, cfg).passed is True


def test_forbidden_phrase_check(cfg_factory, make_post):
    cfg = cfg_factory()
    post = make_post(title="무조건 좋은 정책")
    result = check_post(post, cfg)
    assert result.passed is False
    assert "forbidden_phrase:무조건:title" in result.reasons

    post = make_post(blocks=[{"type": "text", "text": "최고의 선택입니다."}])
    result = check_post(post, cfg)
    assert "forbidden_phrase:최고의:text" in result.reasons

    post = make_post(tags=["완벽"])
    result = check_post(post, cfg)
    assert "forbidden_phrase:완벽:tag" in result.reasons


def test_calc_refs_pass_unknown_and_mismatch(cfg_factory, make_post):
    cfg = cfg_factory()
    assert set(CALCULATORS) >= {"example_sum", "example_percent"}
    assert check_post(make_post(calc_refs={"example_sum": 3.0}), cfg).passed is True

    result = check_post(make_post(calc_refs={"missing_calc": 1.0}), cfg)
    assert result.passed is False
    assert "calc_ref_unknown:missing_calc" in result.reasons

    result = check_post(make_post(calc_refs={"example_sum": 4.0}), cfg)
    assert result.passed is False
    assert "calc_mismatch:example_sum" in result.reasons

    custom = {"custom": lambda: {"value": 1.5}}
    assert (
        check_post(make_post(calc_refs={"custom": 1.5000001}), cfg, calculators=custom).passed
        is True
    )
    assert (
        check_post(make_post(calc_refs={"custom": 1.500002}), cfg, calculators=custom).passed
        is False
    )

    def boom():
        raise RuntimeError("boom")

    result = check_post(make_post(calc_refs={"boom": 1.0}), cfg, calculators={"boom": boom})
    assert "calc_error:boom" in result.reasons

    result = check_post(
        make_post(calc_refs={"weird": 1.0}), cfg, calculators={"weird": lambda: {"a": 1, "b": 2}}
    )
    assert "calc_invalid_result:weird" in result.reasons


def test_block_shape_errors_are_reported(cfg_factory, make_post):
    cfg = cfg_factory()
    assert "invalid_block:text_newline" in check_post(
        make_post(blocks=[{"type": "text", "text": "a\nb"}]), cfg
    ).reasons
    assert "invalid_block:table_ragged" in check_post(
        make_post(blocks=[{"type": "table", "rows": [["a", "b"], ["1"]]}]), cfg
    ).reasons
    assert "invalid_block:table_columns" in check_post(
        make_post(blocks=[{"type": "table", "rows": [[str(i) for i in range(6)]]}]), cfg
    ).reasons
    mixed = [
        {"type": "heading", "text": "a", "level": 2},
        {"type": "heading", "text": "b", "level": 3},
    ]
    assert "invalid_block:heading_level" in check_post(make_post(blocks=mixed), cfg).reasons
    assert "no_blocks" in check_post(make_post(blocks=[]), cfg).reasons
    assert "empty_title" in check_post(make_post(title="  "), cfg).reasons
