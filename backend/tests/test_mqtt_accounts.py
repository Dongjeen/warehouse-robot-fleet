from app.setup.mqtt_accounts import hash_password, new_password, render_password_file, verify_password, write_password_file

# made with `mosquitto_passwd -b file u1 secret` (Mosquitto 2.x)
MOSQUITTO_HASH = (
    "$7$20000$n9pFM2msmDU4Y+W24PNExBNPZ47Ai0S+//Q/6TQs/5NYMdEUcuTo58PcmvRlntPcLZHKu40Wx2H3FQZXSDWe+A==$"
    "8nlqUbOu5CcAX1Q1m0LDCQxQCe/yEt2WnVfThxBDkTg6AiaqL2JBX4ymtkFdmY51ZVdFlkPHpMoVNH0MizkLpw=="
)


def test_reads_a_hash_made_by_mosquitto_passwd():
    assert verify_password("secret", MOSQUITTO_HASH)
    assert not verify_password("Secret", MOSQUITTO_HASH)


def test_own_hash_roundtrip_and_salting():
    pw = new_password()
    a, b = hash_password(pw), hash_password(pw)
    assert a.startswith("$7$20000$") and a != b  # random salt
    assert verify_password(pw, a) and verify_password(pw, b)


def test_password_file(tmp_path):
    text = render_password_file({"AMR-05": "$7$h2", "AMR-04": "$7$h1"})
    assert text == "AMR-04:$7$h1\nAMR-05:$7$h2\n"
    path = tmp_path / "robots.passwd"
    assert write_password_file(str(path), {"AMR-04": "$7$h1"})
    assert path.read_text() == "AMR-04:$7$h1\n"
    assert not write_password_file(str(tmp_path / "missing" / "robots.passwd"), {})
