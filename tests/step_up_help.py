"""For tests of protected changes: the password typed again (app/services/step_up.py)."""


def confirmed(client, headers, password="correct-horse"):
    reply = client.post("/auth/confirm", headers=headers, json={"password": password})
    assert reply.status_code == 200, reply.text
    return headers
