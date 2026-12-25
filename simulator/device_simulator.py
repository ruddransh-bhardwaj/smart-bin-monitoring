import random
import time
from datetime import datetime, timezone
import requests

BASE_URL = "http://127.0.0.1:8000"

SAMPLE_BINS = [
    {
        "bin_id": "BIN-001",
        "device_id": "ESP32-001",
        "name": "Academic Block Main Gate",
        "location": "Academic Block A - Ground Floor",
        "capacity_liters": 100.0,
        "height_cm": 100.0,
        "latitude": 23.0775,
        "longitude": 76.8513,
        "distance_cm": 75.0,
        "battery": 88.0,
    },
    {
        "bin_id": "BIN-002",
        "device_id": "ESP32-002",
        "name": "Central Library Entrance",
        "location": "Library Wing - East",
        "capacity_liters": 120.0,
        "height_cm": 100.0,
        "latitude": 23.0781,
        "longitude": 76.8520,
        "distance_cm": 35.0,
        "battery": 64.0,
    },
    {
        "bin_id": "BIN-003",
        "device_id": "ESP32-003",
        "name": "Student Cafeteria Courtyard",
        "location": "Food Court - North",
        "capacity_liters": 150.0,
        "height_cm": 100.0,
        "latitude": 23.0769,
        "longitude": 76.8508,
        "distance_cm": 50.0,
        "battery": 19.0,  # Simulates low battery condition
    },
]


def setup_bins_and_devices():
    api_keys = {}
    print("=== Setting up Bins & ESP32 Devices ===")
    for item in SAMPLE_BINS:
        bin_payload = {
            "bin_id": item["bin_id"],
            "name": item["name"],
            "location": item["location"],
            "capacity_liters": item["capacity_liters"],
            "height_cm": item["height_cm"],
            "latitude": item["latitude"],
            "longitude": item["longitude"],
        }
        res = requests.post(f"{BASE_URL}/api/bins", json=bin_payload, timeout=10)
        if res.status_code == 201:
            print(f"[CREATED] Bin {item['bin_id']}")
        elif res.status_code == 409:
            print(f"[EXISTS]  Bin {item['bin_id']} already registered")
        else:
            print(f"[ERROR]   Bin {item['bin_id']}: {res.status_code} {res.text}")

        dev_payload = {
            "device_id": item["device_id"],
            "bin_id": item["bin_id"],
            "firmware_version": "v1.0.0-sim",
        }
        dev_res = requests.post(f"{BASE_URL}/api/devices/register", json=dev_payload, timeout=10)
        dev_res.raise_for_status()
        api_keys[item["device_id"]] = dev_res.json()["device_api_key"]
        print(f"[LINKED]  {item['device_id']} -> {item['bin_id']}")

    return api_keys


def run_simulator():
    api_keys = setup_bins_and_devices()
    print("\n=== Streaming Live ESP32 Readings (Press Ctrl+C to stop) ===\n")

    cycle = 0
    while True:
        cycle += 1
        for item in SAMPLE_BINS:
            # Simulate BIN-003 going temporarily offline on every 4th cycle
            if item["bin_id"] == "BIN-003" and cycle % 4 == 0:
                print(f"[OFFLINE] {item['device_id']} skipped transmission (cycle {cycle})")
                continue

            # Decrease distance_cm as trash fills up; reset to empty after reaching critical
            item["distance_cm"] -= random.uniform(4.0, 9.0)
            if item["distance_cm"] <= 4.0:
                print(f"[COLLECTED] {item['bin_id']} emptied! Resetting level.")
                item["distance_cm"] = 94.0

            item["battery"] = max(5.0, round(item["battery"] - random.uniform(0.1, 0.5), 1))

            # Inject one abnormal sensor reading on cycle 5 to test fault logging
            distance_to_send = round(item["distance_cm"], 2)
            if item["bin_id"] == "BIN-002" and cycle == 5:
                distance_to_send = 250.0  # Exceeds 100cm bin height -> triggers sensor_fault

            payload = {
                "device_id": item["device_id"],
                "bin_id": item["bin_id"],
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "sensors": {
                    "distance_cm": distance_to_send,
                    "battery_percentage": item["battery"],
                    "gas_level": round(random.uniform(120.0, 380.0), 1),
                    "temperature": round(random.uniform(24.0, 32.0), 1),
                    "humidity": round(random.uniform(40.0, 65.0), 1),
                },
            }

            headers = {"X-Device-Key": api_keys[item["device_id"]]}
            res = requests.post(
                f"{BASE_URL}/api/devices/readings",
                json=payload,
                headers=headers,
                timeout=10,
            )

            if res.status_code == 200:
                data = res.json()
                print(
                    f"[SENT] {item['bin_id']} | dist={distance_to_send}cm | "
                    f"fill={data['fill_percentage']}% | status={data['condition'].upper()} | "
                    f"batt={item['battery']}%"
                )
            else:
                print(f"[FAULT/ERR] {item['bin_id']} | HTTP {res.status_code}: {res.json().get('detail')}")

        print("-" * 70)
        time.sleep(3)


if __name__ == "__main__":
    run_simulator()
