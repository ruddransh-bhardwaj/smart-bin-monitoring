import hashlib
import secrets
from datetime import datetime, timezone
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.database.connection import get_db

app = FastAPI(title="Smart Bin Monitoring System API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class BinCreate(BaseModel):
    bin_id: str
    name: str
    location: str
    capacity_liters: float = 100.0
    height_cm: float = 100.0
    latitude: Optional[float] = None
    longitude: Optional[float] = None


class DeviceRegister(BaseModel):
    device_id: str
    bin_id: str
    firmware_version: str = "v1.0.0"


class SensorValues(BaseModel):
    distance_cm: Optional[float] = None
    fill_percentage: Optional[float] = None
    battery_percentage: Optional[float] = None
    gas_level: Optional[float] = None
    temperature: Optional[float] = None
    humidity: Optional[float] = None


class DeviceReadingPayload(BaseModel):
    device_id: str
    bin_id: str
    timestamp: Optional[datetime] = None
    sensors: SensorValues


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def get_condition(fill_pct: float) -> str:
    if fill_pct >= 90:
        return "critical"
    if fill_pct >= 80:
        return "high"
    if fill_pct >= 50:
        return "moderate"
    return "normal"


@app.get("/health")
def health_check(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ok", "database": "connected"}


@app.post("/api/bins", status_code=201)
def create_bin(payload: BinCreate, db: Session = Depends(get_db)):
    existing = db.execute(
        text("SELECT bin_id FROM bins WHERE bin_id = :bin_id"),
        {"bin_id": payload.bin_id},
    ).first()
    if existing:
        raise HTTPException(status_code=409, detail="Bin ID already exists")

    db.execute(
        text("""
            INSERT INTO bins (bin_id, name, location, capacity_liters, height_cm, latitude, longitude)
            VALUES (:bin_id, :name, :location, :capacity_liters, :height_cm, :latitude, :longitude)
        """),
        payload.model_dump(),
    )
    db.execute(
        text("""
            INSERT INTO bin_status (bin_id, latest_fill_percentage, condition)
            VALUES (:bin_id, 0, 'normal')
        """),
        {"bin_id": payload.bin_id},
    )
    db.commit()
    return {"message": "Bin registered", "bin_id": payload.bin_id}


@app.get("/api/bins")
def list_bins(db: Session = Depends(get_db)):
    rows = db.execute(
        text("""
            SELECT b.bin_id, b.name, b.location, b.capacity_liters, b.height_cm,
                   b.latitude, b.longitude, b.is_active,
                   s.latest_fill_percentage, s.latest_battery_percentage,
                   s.condition, s.last_updated,
                   d.device_id, d.status AS device_status, d.last_seen_at
            FROM bins b
            LEFT JOIN bin_status s ON b.bin_id = s.bin_id
            LEFT JOIN devices d ON b.bin_id = d.bin_id
            ORDER BY b.bin_id
        """)
    ).mappings().all()
    return list(rows)


@app.get("/api/bins/{bin_id}/history")
def get_bin_history(bin_id: str, limit: int = 50, db: Session = Depends(get_db)):
    rows = db.execute(
        text("""
            SELECT reading_id, device_id, distance_cm, fill_percentage,
                   battery_percentage, gas_level, temperature, humidity, recorded_at
            FROM sensor_readings
            WHERE bin_id = :bin_id
            ORDER BY recorded_at DESC
            LIMIT :limit
        """),
        {"bin_id": bin_id, "limit": limit},
    ).mappings().all()
    return list(rows)


@app.post("/api/devices/register", status_code=201)
def register_device(payload: DeviceRegister, db: Session = Depends(get_db)):
    bin_row = db.execute(
        text("SELECT bin_id FROM bins WHERE bin_id = :bin_id"),
        {"bin_id": payload.bin_id},
    ).first()
    if not bin_row:
        raise HTTPException(status_code=404, detail="Bin not found")

    raw_api_key = secrets.token_hex(24)
    db.execute(
        text("""
            INSERT INTO devices (device_id, bin_id, api_key_hash, firmware_version, status)
            VALUES (:device_id, :bin_id, :api_key_hash, :firmware_version, 'offline')
            ON CONFLICT (device_id) DO UPDATE
            SET bin_id = EXCLUDED.bin_id,
                api_key_hash = EXCLUDED.api_key_hash,
                firmware_version = EXCLUDED.firmware_version
        """),
        {
            "device_id": payload.device_id,
            "bin_id": payload.bin_id,
            "api_key_hash": hash_api_key(raw_api_key),
            "firmware_version": payload.firmware_version,
        },
    )
    db.commit()
    return {
        "message": "Device registered. Save this API key securely.",
        "device_id": payload.device_id,
        "bin_id": payload.bin_id,
        "device_api_key": raw_api_key,
    }


@app.post("/api/devices/readings")
def ingest_sensor_reading(
    payload: DeviceReadingPayload,
    x_device_key: str = Header(..., alias="X-Device-Key"),
    db: Session = Depends(get_db),
):
    device = db.execute(
        text("""
            SELECT d.device_id, d.bin_id, d.api_key_hash, b.height_cm
            FROM devices d
            JOIN bins b ON d.bin_id = b.bin_id
            WHERE d.device_id = :device_id AND d.is_active = TRUE
        """),
        {"device_id": payload.device_id},
    ).mappings().first()

    if not device or device["api_key_hash"] != hash_api_key(x_device_key):
        raise HTTPException(status_code=401, detail="Invalid device credentials")
    if device["bin_id"] != payload.bin_id:
        raise HTTPException(status_code=403, detail="Device is not authorized for this bin")

    height_cm = float(device["height_cm"])
    distance_cm = payload.sensors.distance_cm

    if distance_cm is not None:
        if distance_cm < 0 or distance_cm > height_cm + 10:
            db.execute(
                text("""
                    INSERT INTO device_logs (device_id, event_type, details)
                    VALUES (:device_id, 'sensor_fault', :details)
                """),
                {"device_id": payload.device_id, "details": f"Abnormal distance: {distance_cm} cm"},
            )
            db.commit()
            raise HTTPException(status_code=400, detail="Invalid ultrasonic sensor reading")
        fill_pct = round(max(0.0, min(100.0, ((height_cm - distance_cm) / height_cm) * 100)), 2)
    elif payload.sensors.fill_percentage is not None:
        fill_pct = round(max(0.0, min(100.0, payload.sensors.fill_percentage)), 2)
    else:
        raise HTTPException(status_code=400, detail="Provide distance_cm or fill_percentage")

    recorded_at = payload.timestamp or datetime.now(timezone.utc)
    condition = get_condition(fill_pct)

    db.execute(
        text("""
            INSERT INTO sensor_readings
                (device_id, bin_id, distance_cm, fill_percentage, battery_percentage,
                 gas_level, temperature, humidity, recorded_at)
            VALUES
                (:device_id, :bin_id, :distance_cm, :fill_percentage, :battery_percentage,
                 :gas_level, :temperature, :humidity, :recorded_at)
        """),
        {
            "device_id": payload.device_id,
            "bin_id": payload.bin_id,
            "distance_cm": distance_cm,
            "fill_percentage": fill_pct,
            "battery_percentage": payload.sensors.battery_percentage,
            "gas_level": payload.sensors.gas_level,
            "temperature": payload.sensors.temperature,
            "humidity": payload.sensors.humidity,
            "recorded_at": recorded_at,
        },
    )

    db.execute(
        text("""
            INSERT INTO bin_status (bin_id, latest_fill_percentage, latest_battery_percentage, condition, last_updated)
            VALUES (:bin_id, :fill_pct, :battery_pct, :condition, :recorded_at)
            ON CONFLICT (bin_id) DO UPDATE
            SET latest_fill_percentage = EXCLUDED.latest_fill_percentage,
                latest_battery_percentage = EXCLUDED.latest_battery_percentage,
                condition = EXCLUDED.condition,
                last_updated = EXCLUDED.last_updated
        """),
        {
            "bin_id": payload.bin_id,
            "fill_pct": fill_pct,
            "battery_pct": payload.sensors.battery_percentage,
            "condition": condition,
            "recorded_at": recorded_at,
        },
    )

    db.execute(
        text("""
            UPDATE devices SET status = 'online', last_seen_at = :recorded_at
            WHERE device_id = :device_id
        """),
        {"device_id": payload.device_id, "recorded_at": recorded_at},
    )
    db.commit()

    return {
        "status": "stored",
        "bin_id": payload.bin_id,
        "fill_percentage": fill_pct,
        "condition": condition,
    }
