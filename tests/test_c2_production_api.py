from fastapi.testclient import TestClient


class ProductionBackend:
    def __init__(self):
        self.profiles = []
        self.ap_secret = "not-a-real-ap-secret"

    def list_profiles(self): return list(self.profiles)
    def create_profile(self, profile): self.profiles.append({key: profile[key] for key in ("name", "ssid", "priority")}); return self.profiles[-1]
    def update_profile(self, profile): return self.create_profile(profile)
    def delete_profile(self, name): self.profiles = [profile for profile in self.profiles if profile["name"] != name]
    def reveal_profile(self, name): return {"name": name, "ssid": "home", "password": "not-a-real-password", "priority": 3}
    def reveal_ap_secret(self): return {"password": self.ap_secret}
    def set_ap_secret(self, password): self.ap_secret = password; return {"configured": True}


def test_production_network_api_uses_backend_crud_and_requires_current_pin_for_reveals(tmp_path):
    from garmin_node.api import create_app

    backend = ProductionBackend()
    app = create_app(tmp_path / "data", tmp_path / "db.sqlite", mode="production", network_backend=backend, allowed_origins={"http://192.168.50.1:8088"})
    app.state.auth.set_pin("123456")
    client = TestClient(app)
    csrf = client.post("/api/auth/login", json={"pin": "123456"}).json()["csrf_token"]
    headers = {"X-CSRF-Token": csrf, "Origin": "http://192.168.50.1:8088"}
    profile = {"name": "garmin-wifi-home", "ssid": "home", "password": "not-a-real-password", "priority": 3}

    created = client.post("/api/network/profiles", json=profile, headers=headers)
    assert created.status_code == 200
    assert created.json() == {"name": "garmin-wifi-home", "ssid": "home", "priority": 3}
    assert client.get("/api/network", headers=headers).json()["profiles"] == [{"name": "garmin-wifi-home", "ssid": "home", "priority": 3}]
    assert client.post("/api/network/profiles/garmin-wifi-home/reveal", json={"current_pin": "wrong"}, headers=headers).status_code == 422
    revealed = client.post("/api/network/profiles/garmin-wifi-home/reveal", json={"current_pin": "123456"}, headers=headers)
    assert revealed.json()["password"] == "not-a-real-password"
    assert client.post("/api/network/ap-secret/reveal", json={"current_pin": "123456"}, headers=headers).json()["password"] == "not-a-real-ap-secret"
    assert client.put("/api/network/ap-secret", json={"current_pin": "123456", "password": "changed-not-a-real-secret"}, headers=headers).status_code == 200
    assert client.delete("/api/network/profiles/garmin-wifi-home", headers=headers).status_code == 200
