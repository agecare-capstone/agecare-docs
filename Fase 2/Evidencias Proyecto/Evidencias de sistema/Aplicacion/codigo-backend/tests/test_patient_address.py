"""Domicilio del paciente para la pantalla de emergencia por caída (DAC05-84)."""

from tests.conftest import API, auth, register


async def test_address_is_saved_updated_and_cleared(client):
    fam = await register(client, "fam@agecare.cl")
    F = auth(fam["access_token"])
    res = await client.post(
        f"{API}/patients",
        json={"full_name": "Elena Ramírez", "birth_date": "1948-03-12", "address": "  Av. Irarrázaval 2850, Ñuñoa  "},
        headers=F,
    )
    assert res.status_code == 201, res.text
    pid = res.json()["patient_id"]
    assert res.json()["address"] == "Av. Irarrázaval 2850, Ñuñoa"

    detail = (await client.get(f"{API}/patients/{pid}", headers=F)).json()
    assert detail["address"] == "Av. Irarrázaval 2850, Ñuñoa"

    patched = await client.patch(f"{API}/patients/{pid}", json={"address": "Los Leones 120, Providencia"}, headers=F)
    assert patched.status_code == 200 and patched.json()["address"] == "Los Leones 120, Providencia"

    cleared = await client.patch(f"{API}/patients/{pid}", json={"address": None}, headers=F)
    assert cleared.json()["address"] is None


async def test_address_is_optional_and_limited(client):
    fam = await register(client, "fam@agecare.cl")
    F = auth(fam["access_token"])
    res = await client.post(f"{API}/patients", json={"full_name": "José Ramírez", "birth_date": "1945-11-02"}, headers=F)
    assert res.status_code == 201 and res.json()["address"] is None
    too_long = await client.post(
        f"{API}/patients", json={"full_name": "José Ramírez", "birth_date": "1945-11-02", "address": "x" * 256}, headers=F
    )
    assert too_long.status_code == 422
