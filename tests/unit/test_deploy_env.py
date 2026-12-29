from pathlib import Path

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
