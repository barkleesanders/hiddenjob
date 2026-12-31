"""Tests for ats_prefill.py, driven through a stub ``fcdp`` program.

The stub is a small Python script written into a temporary directory. It
answers the four fcdp subcommands that ats_prefill.py uses (open, js, raw,
shot), serves a fake form from a JSON file, and logs every call so the tests
can see which values were written into which fields.
"""
import importlib.util
import json
import os
import re
import stat
import sys
import textwrap
from pathlib import Path
from unittest import mock

import pytest

SCRIPT = Path(__file__).parents[1] / "ats_prefill.py"
SPEC = importlib.util.spec_from_file_location("ats_prefill", SCRIPT)
ats_prefill = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ats_prefill)

TAB_ID = "1033200830"

STUB = textwrap.dedent(
    """\
    #!{python}
    import json, os, sys
    from pathlib import Path

    args = sys.argv[1:]
    with open(os.environ["STUB_LOG"], "a") as log:
        log.write(json.dumps(args) + "\\n")
    cmd = args[0]
    if cmd == "open":
        print(os.environ.get("STUB_OPEN_OUTPUT", "opened tab {tab}"))
    elif cmd == "js":
        code = args[2]
        if "JSON.stringify" in code:
            page = json.loads(Path(os.environ["STUB_PAGE"]).read_text())
            print(json.dumps(page))
        elif "querySelectorAll('button" in code:
            print("clicked")
        else:
            print("ok")
    elif cmd == "raw":
        method = args[2]
        if method == "DOM.getDocument":
            print(json.dumps({{"result": {{"root": {{"nodeId": 1}}}}}}))
        else:
            print(json.dumps({{"result": {{}}}}))
    elif cmd == "shot":
        Path(args[2]).write_bytes(b"png")
    else:
        sys.stderr.write("unknown command: " + cmd)
        sys.exit(1)
    """
)

PROFILE = {
    "full_name": "Pat Example",
    "first_name": "Pat",
    "last_name": "Example",
    "email": "pat@example.test",
    "phone": "555-0100",
    "city": "San Francisco",
    "state": "CA",
    "country": "United States",
}


def field(i, **attrs):
    base = {"i": i, "tag": "INPUT", "type": "text", "name": "", "id": "", "placeholder": "", "aria": "", "label": "", "value": ""}
    base.update(attrs)
    return base


@pytest.fixture
def stub(tmp_path, monkeypatch):
    """Install a stub fcdp in a temporary directory and return a helper."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fcdp = bin_dir / "fcdp"
    fcdp.write_text(STUB.format(python=sys.executable, tab=TAB_ID))
    fcdp.chmod(fcdp.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    log = tmp_path / "calls.jsonl"
    page = tmp_path / "page.json"
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    monkeypatch.setenv("HIDDENJOB_FCDP", str(fcdp))
    monkeypatch.setenv("STUB_LOG", str(log))
    monkeypatch.setenv("STUB_PAGE", str(page))
    monkeypatch.delenv("HIDDENJOB_AUTOSUBMIT", raising=False)

    class Stub:
        path = str(fcdp)

        def run(self, fields, extra_args=(), profile=None):
            page.write_text(json.dumps({"url": "https://example.test/apply", "title": "Apply", "text": "", "captcha": False, "password": False, "fields": fields}))
            profile_path = tmp_path / "profile.json"
            profile_path.write_text(json.dumps({**(profile or PROFILE), "resume_path": str(resume)}))
            evidence = tmp_path / "evidence"
            argv = ["ats_prefill.py", "--url", "https://example.test/apply", "--profile", str(profile_path), "--evidence-dir", str(evidence), *extra_args]
            with mock.patch.object(sys, "argv", argv), mock.patch.object(ats_prefill.time, "sleep"):
                code = ats_prefill.main()
            result = json.loads((evidence / "prefill-result.json").read_text())
            return code, result

        def calls(self):
            if not log.exists():
                return []
            return [json.loads(line) for line in log.read_text().splitlines()]

        def writes(self):
            """Map field index -> value written by set_value."""
            out = {}
            for call in self.calls():
                if call[0] != "js":
                    continue
                m = re.search(r"filter\(visible\)\[(\d+)\]", call[2])
                v = re.search(r"\.call\(e,(\".*?\")\)", call[2])
                if m and v:
                    out[int(m.group(1))] = json.loads(v.group(1))
            return out

    return Stub()


def test_open_tab_reads_tab_id_from_fcdp_output(stub):
    assert ats_prefill.open_tab(stub.path, "https://example.test/apply") == TAB_ID


def test_open_tab_still_fails_without_an_id(stub, monkeypatch):
    monkeypatch.setenv("STUB_OPEN_OUTPUT", "opened tab")
    with pytest.raises(RuntimeError, match="could not determine browser tab id"):
        ats_prefill.open_tab(stub.path, "https://example.test/apply")


def test_patterns_have_no_literal_backslashes():
    for pattern, _ in ats_prefill.FIELD_PATTERNS:
        assert "\\\\" not in pattern, pattern


def test_name_email_city_state_form_is_filled(stub):
    fields = [
        field(0, name="name", label="Name"),
        field(1, name="email", type="email", label="Email"),
        field(2, name="city", label="City"),
        field(3, name="state", label="State"),
    ]
    code, result = stub.run(fields)
    assert code == 0
    assert result["tab"] == TAB_ID
    assert result["outcome"] == "prefilled"
    assert result["filled"] == ["full_name", "email", "city", "state"]
    assert stub.writes() == {0: "Pat Example", 1: "pat@example.test", 2: "San Francisco", 3: "CA"}


@pytest.mark.parametrize("attrs", [
    {"name": "company_name", "label": "Company name"},
    {"name": "company name"},
    {"label": "Company name"},
    {"name": "username", "label": "Username"},
    {"id": "username"},
])
def test_company_name_and_username_do_not_get_the_persons_name(stub, attrs):
    fields = [field(0, **attrs), field(1, name="name", label="Full name")]
    code, result = stub.run(fields)
    assert code == 0
    assert result["filled"] == ["full_name"]
    assert stub.writes() == {1: "Pat Example"}


@pytest.mark.parametrize("attrs, key", [
    ({"name": "full_name"}, "full_name"),
    ({"label": "Full Name"}, "full_name"),
    ({"name": "q_17", "label": "  Name  "}, "full_name"),
    ({"name": "first_name"}, "first_name"),
    ({"name": "lname"}, "last_name"),
    ({"name": "candidate_city"}, "city"),
    ({"aria": "City / Town"}, "city"),
    ({"name": "tel"}, "phone"),
    ({"label": "Mobile phone"}, "phone"),
    ({"label": "State/Province"}, "state"),
    ({"id": "state"}, "state"),
    ({"name": "country"}, "country"),
])
def test_each_attribute_is_matched_on_its_own(attrs, key):
    assert ats_prefill.match_field(field(0, **attrs), PROFILE) == key


@pytest.mark.parametrize("attrs", [
    {"name": "ethnicity", "label": "Ethnicity"},
    {"name": "hotel_preference"},
    {"name": "statement", "label": "Personal statement"},
    {"name": "company_name", "label": "Company name"},
    {"name": "username", "label": "Username"},
])
def test_unrelated_fields_are_left_alone(attrs):
    assert ats_prefill.match_field(field(0, **attrs), PROFILE) is None


def test_falls_through_to_a_later_key_when_profile_lacks_the_first(stub):
    profile = {k: v for k, v in PROFILE.items() if k != "first_name"}
    assert ats_prefill.match_field(field(0, name="first_name"), profile) is None
    assert ats_prefill.match_field(field(0, name="email"), profile) == "email"


def test_prefill_without_submit_never_clicks(stub):
    code, result = stub.run([field(0, name="name")])
    assert code == 0
    assert "submit_click" not in result
    assert not any(c[0] == "js" and "querySelectorAll('button" in c[2] for c in stub.calls())


def test_submit_flag_without_env_is_refused(stub):
    with pytest.raises(SystemExit, match="HIDDENJOB_AUTOSUBMIT=1"):
        stub.run([field(0, name="name")], extra_args=["--submit"])
    assert stub.calls() == []


def test_submit_without_confirmation_text_is_unverified(stub, monkeypatch):
    monkeypatch.setenv("HIDDENJOB_AUTOSUBMIT", "1")
    code, result = stub.run([field(0, name="name")], extra_args=["--submit"])
    assert result["submit_click"] == "clicked"
    assert result["outcome"] == "submit-unverified"
    assert code == 2
