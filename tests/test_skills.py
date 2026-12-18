

def test_a_mail_draft_with_no_one_named_is_a_blank_draft_at_the_end():
    from fastcu import skills as SK, memory as M
    SK.use(M.Memory())
    try:
        sk = SK.parse("compose an email".split())
        assert sk.kind == "draft" and not sk.ready and sk.url.endswith("to=") and not sk.problem
        assert SK.holding("compose an email".split())
        assert SK.parse("compose an email to".split()) is None
        assert SK.parse("write a message".split()) is None
    finally:
        SK.use(None)
