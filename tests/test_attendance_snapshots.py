"""Paginacion estable: todas las paginas provienen del mismo snapshot.

Ninguna prueba contacta el dispositivo fisico: se usa el doble de `FakeReader`,
que cuenta las lecturas fisicas simuladas.
"""
from __future__ import annotations

import pytest

from app.services.snapshots import SnapshotExpired, SnapshotStore, get_snapshot_store


@pytest.fixture(autouse=True)
def store_limpio():
    """Cada prueba arranca con el store compartido vacio."""
    get_snapshot_store().clear()
    yield
    get_snapshot_store().clear()


def test_la_primera_pagina_crea_un_snapshot(client, auth_headers, fake_reader):
    response = client.get("/attendance", params={"date": "2026-11-11"}, headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["snapshot_id"]
    assert fake_reader.attendance_calls == 1
    assert body["total"] == 3


def test_la_segunda_pagina_con_el_mismo_snapshot_no_vuelve_a_leer_el_reloj(
    client, auth_headers, fake_reader
):
    primera = client.get("/attendance", params={"date": "2026-11-11"}, headers=auth_headers).json()
    snapshot_id = primera["snapshot_id"]
    assert fake_reader.attendance_calls == 1

    segunda = client.get(
        "/attendance",
        params={"snapshot_id": snapshot_id, "limit": 2, "offset": 2},
        headers=auth_headers,
    )
    assert segunda.status_code == 200
    body = segunda.json()
    # El dispositivo no se vuelve a consultar.
    assert fake_reader.attendance_calls == 1
    assert body["snapshot_id"] == snapshot_id
    assert body["count"] == 1
    assert body["offset"] == 2


def test_el_total_permanece_estable_entre_paginas(client, auth_headers, fake_reader):
    primera = client.get("/attendance", params={"date": "2026-11-11"}, headers=auth_headers).json()
    total = primera["total"]
    for offset in (0, 1, 2, 3):
        body = client.get(
            "/attendance",
            params={"snapshot_id": primera["snapshot_id"], "limit": 1, "offset": offset},
            headers=auth_headers,
        ).json()
        assert body["total"] == total
    assert fake_reader.attendance_calls == 1


def test_los_filtros_permanecen_iguales_al_reutilizar_el_snapshot(
    client, auth_headers, fake_reader
):
    primera = client.get(
        "/attendance",
        params={"from": "2026-11-01", "to": "2026-11-11"},
        headers=auth_headers,
    ).json()
    segunda = client.get(
        "/attendance",
        params={"snapshot_id": primera["snapshot_id"], "limit": 2, "offset": 2},
        headers=auth_headers,
    ).json()
    assert segunda["filters"] == primera["filters"]
    assert segunda["filters"]["from"] == "2026-11-01"
    assert segunda["filters"]["to"] == "2026-11-11"
    assert segunda["filters"]["date"] is None


def test_los_filtros_se_reenvian_de_forma_coherente_con_el_snapshot(
    client, auth_headers, fake_reader
):
    primera = client.get("/attendance", params={"ci": "4458643"}, headers=auth_headers).json()
    segunda = client.get(
        "/attendance",
        params={"snapshot_id": primera["snapshot_id"], "ci": "4458643", "limit": 1, "offset": 1},
        headers=auth_headers,
    )
    assert segunda.status_code == 200
    assert segunda.json()["filters"]["ci"] == "4458643"
    assert fake_reader.attendance_calls == 1


def test_filtros_distintos_al_snapshot_dan_error_controlado(client, auth_headers, fake_reader):
    primera = client.get("/attendance", params={"ci": "4458643"}, headers=auth_headers).json()
    response = client.get(
        "/attendance",
        params={"snapshot_id": primera["snapshot_id"], "ci": "4458644"},
        headers=auth_headers,
    )
    assert response.status_code == 400
    assert "snapshot_filter_mismatch" in response.json()["detail"]
    assert fake_reader.attendance_calls == 1


def test_un_snapshot_inexistente_da_error_controlado(client, auth_headers, fake_reader):
    response = client.get(
        "/attendance", params={"snapshot_id": "no-existe"}, headers=auth_headers
    )
    assert response.status_code == 400
    assert "snapshot_expired" in response.json()["detail"]
    assert fake_reader.attendance_calls == 0


def test_un_snapshot_expirado_da_error_controlado(client, auth_headers, fake_reader):
    ahora = {"valor": 1000.0}
    store = SnapshotStore(ttl_seconds=60, max_entries=4, clock=lambda: ahora["valor"])
    app = client.app
    from app.services.snapshots import get_snapshot_store

    app.dependency_overrides[get_snapshot_store] = lambda: store
    primera = client.get("/attendance", params={"date": "2026-11-11"}, headers=auth_headers).json()
    assert primera["snapshot_id"]
    # El TTL vence.
    ahora["valor"] += 61
    response = client.get(
        "/attendance",
        params={"snapshot_id": primera["snapshot_id"], "offset": 1},
        headers=auth_headers,
    )
    assert response.status_code == 400
    assert "snapshot_expired" in response.json()["detail"]
    assert fake_reader.attendance_calls == 1


def test_una_nueva_peticion_sin_snapshot_crea_un_snapshot_nuevo(
    client, auth_headers, fake_reader
):
    primera = client.get("/attendance", params={"date": "2026-11-11"}, headers=auth_headers).json()
    segunda = client.get("/attendance", params={"date": "2026-11-11"}, headers=auth_headers).json()
    assert primera["snapshot_id"] != segunda["snapshot_id"]
    # Sin snapshot cada peticion vuelve a consultar el dispositivo.
    assert fake_reader.attendance_calls == 2
    assert primera["total"] == segunda["total"]


def test_el_orden_es_determinista(client, auth_headers):
    body = client.get("/attendance", headers=auth_headers).json()
    marcas = [record["timestamp"] for record in body["records"]]
    assert marcas == sorted(marcas)
    assert marcas == [
        "2026-10-31T08:05:00",
        "2026-11-01T08:00:00",
        "2026-11-05T12:00:00",
        "2026-11-11T07:55:20",
        "2026-11-11T08:05:00",
        "2026-11-11T09:10:05",
    ]


def test_el_orden_no_cambia_entre_paginas_del_snapshot(client, auth_headers):
    primera = client.get("/attendance", headers=auth_headers).json()
    pagina = client.get(
        "/attendance",
        params={"snapshot_id": primera["snapshot_id"], "limit": 3, "offset": 3},
        headers=auth_headers,
    ).json()
    combined = [record["record_id"] for record in primera["records"][:3]] + [
        record["record_id"] for record in pagina["records"]
    ]
    assert combined == [record["record_id"] for record in primera["records"]]


def test_el_snapshot_expira_tras_el_ttl_configurado():
    ahora = {"valor": 0.0}
    store = SnapshotStore(ttl_seconds=30, max_entries=4, clock=lambda: ahora["valor"])
    snapshot = store.create([{"record_id": "a"}], filters={"ci": None})
    assert store.get(snapshot.snapshot_id).total == 1
    ahora["valor"] = 29
    assert store.get(snapshot.snapshot_id).total == 1
    ahora["valor"] = 31
    with pytest.raises(SnapshotExpired):
        store.get(snapshot.snapshot_id)


def test_el_limite_de_snapshots_descarta_el_mas_antiguo():
    store = SnapshotStore(ttl_seconds=300, max_entries=2)
    primero = store.create([{"record_id": "1"}])
    store.create([{"record_id": "2"}])
    tercero = store.create([{"record_id": "3"}])
    assert len(store) == 2
    with pytest.raises(SnapshotExpired):
        store.get(primero.snapshot_id)
    assert store.get(tercero.snapshot_id).total == 1


def test_sin_snapshot_id_la_api_sigue_soportando_los_filtros(client, auth_headers):
    body = client.get("/attendance", params={"ci": "4458643"}, headers=auth_headers).json()
    assert body["total"] == 3
    assert all(record["user_id"] == "4458643" for record in body["records"])
