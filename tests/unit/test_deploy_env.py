from adce.deploy.make_env import PLACEHOLDERS, SECRETS, render


def test_generated_environment_enables_pgadmin_with_a_unique_password():
    values = dict(line.split("=", 1) for line in render().splitlines()
                  if line and not line.startswith("#"))
    assert values["COMPOSE_PROFILES"] == "tools"
    assert values["PGADMIN_DEFAULT_EMAIL"] == "admin@example.com"
    password = values["PGADMIN_DEFAULT_PASSWORD"]
    assert len(password) >= 16 and password not in PLACEHOLDERS
    assert password not in {values[name] for name in SECRETS}
