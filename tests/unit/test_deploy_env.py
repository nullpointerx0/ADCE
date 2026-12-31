from pathlib import Path

from adce.audit import anchor
from adce.deploy import init
from adce.deploy.make_env import HOST_PORTS, PLACEHOLDERS, SECRETS, render

ROOT = Path(__file__).resolve().parents[2]


def test_generated_environment_enables_pgadmin_with_a_unique_password():
    values = dict(line.split("=", 1) for line in render().splitlines()
                  if line and not line.startswith("#"))
    assert values["COMPOSE_PROFILES"] == "tools"
    assert values["PGADMIN_DEFAULT_EMAIL"] == "admin@example.com"
    password = values["PGADMIN_DEFAULT_PASSWORD"]
    assert len(password) >= 16 and password not in PLACEHOLDERS
    assert password not in {values[name] for name in SECRETS}


def test_generated_port_settings_are_commented_out_and_match_the_compose_defaults():
    text = render()
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    for name, port in HOST_PORTS.items():
        assert f"\n# {name}={port}\n" in text
        assert f"127.0.0.1:${{{name}:-{port}}}:" in compose


def test_only_the_anchor_public_key_is_copied_for_the_page_and_a_stale_copy_is_replaced(tmp_path, monkeypatch):
    signing, page = tmp_path / "signing", tmp_path / "page"
    monkeypatch.setenv("ANCHOR_KEY_DIR", str(signing))
    monkeypatch.setenv("ANCHOR_PUBLIC_DIR", str(page))
    anchor.generate_key_pair()
    page.mkdir()
    (page / anchor._public_path(page).name).write_text("stale")
    init.publish_anchor_public_key()
    assert [p.name for p in page.iterdir()] == [anchor._public_path(page).name]
    assert anchor.key_id(anchor.load_public_key(page)) == anchor.key_id(anchor.load_public_key(signing))


def test_the_page_server_never_mounts_the_volume_with_the_anchor_private_key():
    compose = (ROOT / "docker" / "compose.demo.yml").read_text(encoding="utf-8")
    page = compose.split("\n  demo-ui:\n", 1)[1].split("\nvolumes:\n", 1)[0]
    assert "- anchor_public:/run/anchor_keys:ro" in page
    assert "- anchor_keys:" not in page
