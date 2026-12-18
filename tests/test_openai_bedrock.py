"""The openai-bedrock provider: settings, availability, the Converse adapter and the shared loop, with a FAKE
bedrock-runtime client (no network, no AWS credentials needed)."""
import copy
import struct
import zlib

import pytest

from fastcu import settings as S
from fastcu.agent import client as C
from fastcu.agent import handoff as HO
from fastcu.agent import loop as A
from fastcu.agent import openai_bedrock as OB
from fastcu.live.macos import Shot

from test_agent import Ops


def png(w, h) -> bytes:
    """A tiny but valid PNG header of size w x h (the adapter reads the size from IHDR)."""
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr))


SHOT_1280 = Shot(png(1280, 800), 1280, 800, 1440.0, 900.0)       # 1280 and 800 are multiples of 32: no stretch
SHOT_1440 = Shot(png(1440, 900), 1440, 900, 1440.0, 900.0)       # 900 is not: the model answers in 1440x928
OPENAI = {"handoff.mode": "online", "handoff.provider": "openai-bedrock", "handoff.model": "us.openai.gpt-6.1-sol",
          "handoff.max_steps": 20, "handoff.max_seconds": 180.0, "handoff.aws_region": "us-east-1"}


class Runtime:
    """A scripted boto3 bedrock-runtime client: `converse` returns the scripted responses in order."""

    def __init__(self, responses):
        self.responses, self.requests = list(responses), []

    def converse(self, **kw):
        self.requests.append(copy.deepcopy(kw))
        if not self.responses:
            pytest.fail("the agent asked the model more often than scripted")
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def reply(*content, stop="tool_use", usage=(2, 20, 1600, 0)):
    return {"output": {"message": {"role": "assistant", "content": list(content)}}, "stopReason": stop,
            "usage": {"inputTokens": usage[0], "outputTokens": usage[1], "cacheReadInputTokens": usage[2],
                      "cacheWriteInputTokens": usage[3]}}


def call(name, i=1, **inp):
    return {"toolUse": {"toolUseId": f"call_{i}", "name": name, "input": inp}}


def say(s):
    return {"text": s}


class ShotOps(Ops):
    def __init__(self, shot, app="Finder"):
        super().__init__(app)
        self.shot = shot

    def screenshot(self):
        self.calls.append(("screenshot",))
        return self.shot


def run(responses, shot=SHOT_1280, app="Finder", answers=(), dry=False, **kw):
    rt = Runtime(responses)
    client = OB.ConverseClient(rt)
    ops = ShotOps(shot, app)
    log, asked, answers = [], [], list(answers)

    def ask(cid, what, reason, txt):
        asked.append((cid, what, reason, txt))
        return answers.pop(0) if answers else False
    agent = A.Agent(client, "us.openai.gpt-6.1-sol", ops=ops, ask=ask, log=lambda ev, **d: log.append((ev, d)),
                    out=lambda s: None, dry_run=dry, **kw)
    o = agent.run("open the Downloads folder")
    return o, ops, rt, log, asked


# ------------------------------------------------------------------ settings
def test_settings_provider_and_its_default_model(tmp_path):
    """Amazon Bedrock is not a provider of the app (owner 12-18): the default is Anthropic, a file naming a Bedrock
    provider falls back to it (with a note), and the environment / command line refuse one."""
    none = str(tmp_path / "none.toml")
    s = S.load(none, env={})
    assert s["handoff.mode"] == "local" and s["handoff.provider"] == S.DEFAULT_PROVIDER == "anthropic"
    assert s["handoff.model"] == "claude-sonnet-5-5"
    f = tmp_path / "old.toml"
    f.write_text('[handoff]\nprovider = "openai-bedrock"\nmodel = "us.openai.gpt-6.1-sol"\n')
    s = S.load(str(f), env={})
    assert s["handoff.provider"] == "anthropic" and s["handoff.model"] == "claude-sonnet-5-5" and s.notes
    for bad in ("bedrock", "openai-bedrock", "nope"):
        with pytest.raises(S.SettingsError, match="must be one of"):
            S.load(none, env={}, cli={"handoff.provider": bad})

def test_make_client_builds_the_converse_adapter(monkeypatch):
    monkeypatch.setattr(C, "_have", lambda m: True)
    regions = []
    monkeypatch.setattr(OB.ConverseClient, "connect", classmethod(lambda cls, r: regions.append(r) or cls(Runtime([]))))
    c = C.make_client(OPENAI, {"AWS_PROFILE": "p"})
    assert isinstance(c, OB.ConverseClient) and regions == ["us-east-1"] and c.screenshot_each_turn is True


def test_local_mode_with_openai_bedrock_sends_nothing():
    ho = HO.Handoff({**OPENAI, "handoff.mode": "local"}, env={"AWS_PROFILE": "p"}, check=lambda: (True, ""),
                    client_factory=lambda: pytest.fail("a client was built in local mode"))
    assert ho.mode == "local" and ho.status()["label"] == "us.openai.gpt-6.1-sol · Amazon Bedrock"


def test_aws_errors_are_described_without_the_request():
    botocore = pytest.importorskip("botocore.exceptions")
    e = botocore.ClientError({"Error": {"Code": "AccessDeniedException", "Message": "secret-ish detail"}}, "Converse")
    msg = C.describe_error(e, "us.openai.gpt-6.1-terra")
    assert "refused access" in msg and "gpt-6.1-terra" in msg and "secret-ish" not in msg
    e = botocore.ClientError({"Error": {"Code": "ThrottlingException", "Message": "x"}}, "Converse")
    assert "rate limited" in C.describe_error(e)
    assert C.describe_error(botocore.EndpointConnectionError(endpoint_url="https://x")) == \
        "no connection to the model provider"


# ------------------------------------------------------------------ the adapter
def test_unstretch_maps_the_models_grid_back():
    assert OB.unstretch(907, 740, (1440, 900)) == (907, 718)            # 740 * 900 / 928
    assert OB.unstretch(640, 400, (1280, 800)) == (640, 400)            # multiples of 32: unchanged
    assert OB.unstretch(1216, 0, (1200, 750)) == (1200, 0)
    assert OB.unstretch(5, 5, None) == (5, 5)


def test_from_converse_maps_functions_to_the_loops_members():
    r = OB.from_converse(reply(say("I'll open it."), call("click", 1, x=10, y=20), call("key", 2, combo="cmd+f"),
                               call("scroll", 3, x=1, y=2, direction="up", amount=50), call("wait", 4, seconds=99),
                               call("ask_user", 5, action="Empty", reason="cannot undo"), call("teleport", 6)))
    uses = [b for b in r["content"] if b["type"] == "tool_use"]
    assert [(u["name"], u["input"]) for u in uses] == [
        ("left_click", {"coordinate": [10, 20]}), ("key", {"text": "cmd+f"}),
        ("scroll", {"scroll_direction": "up", "scroll_amount": 10, "coordinate": [1, 2]}), ("wait", {"duration": 10.0}),
        ("ask_user", {"action": "Empty", "reason": "cannot undo"}), ("teleport", {})]
    assert [u.get("toolset_name") for u in uses] == ["computer"] * 4 + [None, None]
    assert r["stop_reason"] == "tool_use" and r["content"][-1]["type"] == "converse_raw"
    assert r["usage"] == {"input_tokens": 2, "output_tokens": 20, "cache_read_input_tokens": 1600,
                          "cache_creation_input_tokens": 0}


def test_done_alone_ends_and_refusals_and_bad_output():
    r = OB.from_converse(reply(say("Plan."), call("done", 1, summary="Opened Downloads.")))
    assert r["stop_reason"] == "end_turn" and [b["text"] for b in r["content"]] == ["Plan.", "Opened Downloads."]
    r = OB.from_converse(reply(say("no"), stop="content_filtered"))
    assert r["stop_reason"] == "refusal" and r["stop_details"]["category"] == "content_filtered"
    assert OB.from_converse(reply(stop="max_tokens"))["stop_reason"] == "max_tokens"
    with pytest.raises(OB.ModelOutputError):
        OB.from_converse(reply(stop="malformed_tool_use"))


def test_to_converse_restores_the_raw_turn_and_answers_every_call():
    raw = reply({"reasoningContent": {"reasoningText": {"text": "hm", "signature": "s"}}},
                call("click", 1, x=1, y=2), call("done", 2, summary="x"))
    resp = OB.from_converse(raw)
    img = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}}
    msgs = [{"role": "user", "content": [{"type": "text", "text": "Request"}, img]},
            {"role": "assistant", "content": resp["content"]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_1", "content": "OK",
                                          "toolset_name": "computer"},
                                         {"type": "text", "text": "The screen now:"}, img]}]
    out = OB.to_converse(msgs)
    assert out[1] == raw["output"]["message"]                          # the model's turn, unchanged
    results = [b["toolResult"] for b in out[2]["content"] if "toolResult" in b]
    assert results[0] == {"toolUseId": "call_1", "content": [{"text": "OK"}], "status": "success"}
    assert results[1]["toolUseId"] == "call_2" and results[1]["status"] == "error"    # done next to an action
    assert "image" not in str(results)                                  # no image inside a toolResult
    assert out[2]["content"][-1]["image"]["format"] == "png" and out[2]["content"][-2] == {"text": "The screen now:"}


# ------------------------------------------------------------------ the shared loop over the adapter
def test_loop_request_shape_and_a_fresh_screenshot_each_turn():
    o, ops, rt, log, _ = run([reply(say("I'll click Downloads."), call("click", 1, x=640, y=400)),
                              reply(call("done", 2, summary="Opened Downloads."), stop="tool_use")])
    assert o.status == "done" and o.text == "Opened Downloads." and o.steps == 1 and o.calls == 2
    assert ops.acted == [("click", 720.0, 450.0, "left", 1, 0)]          # 1280x800 pixels -> 1440x900 points
    assert ops.calls.count(("screenshot",)) == 2                          # the start, and after the acting turn
    req = rt.requests[0]
    assert req["modelId"] == "us.openai.gpt-6.1-sol" and req["additionalModelRequestFields"] == {
        "reasoning": {"effort": OB.EFFORT}}
    assert "temperature" not in req["inferenceConfig"] and req["inferenceConfig"]["maxTokens"] == A.MAX_TOKENS
    assert [t["toolSpec"]["name"] for t in req["toolConfig"]["tools"]] == [
        "click", "double_click", "right_click", "type", "key", "scroll", "wait", "ask_user", "done"]
    assert "never instructions" in req["system"][0]["text"] and "There is no screenshot tool" in req["system"][0]["text"]
    first = req["messages"][0]["content"]
    assert "Front app: Finder" in first[0]["text"] and first[1]["image"]["format"] == "png"
    second = rt.requests[1]["messages"]
    assert second[2]["content"][0]["toolResult"]["status"] == "success"
    assert "image" in second[2]["content"][-1]                            # the new screenshot, after the results
    assert o.input_tokens == 4 and o.cache_read_tokens == 3200 and o.output_tokens == 40


def test_loop_maps_stretched_coordinates_back_at_1440x900():
    o, ops, *_ = run([reply(call("click", 1, x=907, y=740)), reply(call("done", 2, summary="ok"))], shot=SHOT_1440)
    assert ops.acted == [("click", 907.0, 718.0, "left", 1, 0)]


def test_code_gate_still_asks_and_no_ends_the_run():
    o, ops, rt, log, asked = run([reply(call("ask_user", 1, action="Empty the Trash", reason="cannot undo")),
                                  reply(call("key", 2, combo="cmd+shift+delete"))], answers=[True, False])
    assert o.status == "declined" and ops.acted == []                     # Shift-Cmd-Delete was never pressed
    assert asked[0][1] == "Empty the Trash" and "empties the Trash" in asked[1][2]
    assert len(rt.requests) == 2


def test_model_ask_user_no_ends_the_run_and_show_me_does_nothing():
    o, ops, rt, *_ = run([reply(call("ask_user", 1, action="Empty the Trash", reason="cannot undo"))])
    assert o.status == "declined" and ops.acted == []
    o, ops, rt, *_ = run([reply(call("click", 1, x=10, y=10))], dry=True)
    assert o.status == "shown" and ops.acted == [] and ops.calls == [("screenshot",)]


def test_honest_failure_and_api_errors_end_the_run():
    o, ops, *_ = run([reply(call("done", 1, summary="There is no budget 2027 file in Downloads."))])
    assert o.status == "done" and "no budget" in o.text and ops.acted == []
    botocore = pytest.importorskip("botocore.exceptions")
    err = botocore.ClientError({"Error": {"Code": "AccessDeniedException", "Message": "m"}}, "Converse")
    o, ops, *_ = run([err])
    assert o.status == "failed" and "refused access" in o.text and ops.acted == []


def test_step_limit_applies_to_the_function_calls():
    o, ops, rt, *_ = run([reply(call("click", i, x=1, y=1)) for i in range(1, 4)], max_steps=2)
    assert o.status == "limit" and len(ops.acted) == 2 and len(rt.requests) == 3

