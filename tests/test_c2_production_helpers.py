import os


def test_ap_helper_rejects_newlines_and_preserves_only_a_configured_marker(tmp_path):
    from garmin_node.ap_helper import APSecretHelper, validate_ap_request
    from garmin_node.wifi_helper import HelperInputError

    profile = tmp_path / "garmin-work-ap.nmconnection"
    profile.write_text("[connection]\nid=garmin-work-ap\n[wifi-security]\npsk=not-a-real-ap-secret\n")
    os.chmod(profile, 0o600)
    helper = APSecretHelper(profile)
    assert helper.handle({"operation": "reveal"}) == {"ok": True, "secret": {"password": "not-a-real-ap-secret"}, "error": None}
    assert helper.handle({"operation": "set", "password": "changed-not-a-real-secret"}) == {"ok": True, "secret": {"configured": True}}
    try:
        validate_ap_request({"operation": "set", "password": "bad\nvalue"})
    except HelperInputError:
        pass
    else:
        raise AssertionError("newline must be rejected")


def test_web_ui_never_reflects_helper_error_bodies_or_retains_password_values():
    source = (Path(__file__).parents[1] / "garmin_node" / "web" / "app.js").read_text()
    assert "await response.text()" not in source
    # v2.0 F5: no Wi-Fi password or webhook secret fields remain in the UI.
    html = (Path(__file__).parents[1] / "garmin_node" / "web" / "index.html").read_text()
    for field in ("wifi-password", "webhook-secret", "simulace C1"):
        assert field not in html and field not in source


from pathlib import Path
