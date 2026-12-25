import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.auth import (
    create_access_token,
    get_current_user,
    hash_password,
    require_roles,
    verify_password,
)
from app.database.connection import get_db
from app.services.automation import (
    create_alert_if_not_active,
    evaluate_sensor_events,
    handle_sensor_fault,
)
from app.services.websocket_manager import ws_manager

app = FastAPI(title="Smart Bin Monitoring System API", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# -------------------- Schemas --------------------
class UserRegister(BaseModel):
    name: str
    email: str
    password: str
    role: Literal["admin", "facility_manager", "supervisor", "employee"] = "employee"


class UserLogin(BaseModel):
    email: str
    password: str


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


class TaskCreate(BaseModel):
    bin_id: str
    assigned_employee_id: Optional[int] = None
    priority: Literal["low", "normal", "high", "critical"] = "high"


class TaskStatusUpdate(BaseModel):
    status: Literal["Accepted", "In Progress", "Collected", "Verified"]
    photo_url: Optional[str] = None


VALID_TASK_TRANSITIONS = {
    "Assigned": {"Accepted"},
    "Accepted": {"In Progress"},
    "In Progress": {"Collected"},
    "Collected": {"Verified"},
    "Verified": set(),
}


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


# -------------------- Health --------------------
@app.get("/health", tags=["System"])
def health_check(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ok", "database": "connected"}


# -------------------- Auth & Users --------------------
@app.post("/api/auth/register", status_code=201, tags=["Auth"])
def register_user(payload: UserRegister, db: Session = Depends(get_db)):
    existing = db.execute(
        text("SELECT user_id FROM users WHERE email = :email"),
        {"email": payload.email.lower()},
    ).first()
    if existing:
        raise HTTPException(status_code=409, detail="Email already registered")

    row = db.execute(
        text("""
            INSERT INTO users (name, email, password_hash, role)
            VALUES (:name, :email, :password_hash, :role)
            RETURNING user_id, name, email, role, is_active, created_at
        """),
        {
            "name": payload.name,
            "email": payload.email.lower(),
            "password_hash": hash_password(payload.password),
            "role": payload.role,
        },
    ).mappings().first()
    db.commit()
    return dict(row)


@app.post("/api/auth/login", tags=["Auth"])
def login_user(payload: UserLogin, db: Session = Depends(get_db)):
    user = db.execute(
        text("""
            SELECT user_id, name, email, password_hash, role, is_active
            FROM users
            WHERE email = :email
        """),
        {"email": payload.email.lower()},
    ).mappings().first()

    if not user or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    if not user["is_active"]:
        raise HTTPException(status_code=403, detail="Account is disabled")

    token = create_access_token(
        {"user_id": user["user_id"], "email": user["email"], "role": user["role"], "name": user["name"]}
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "user_id": user["user_id"],
            "name": user["name"],
            "email": user["email"],
            "role": user["role"],
        },
    }


@app.get("/api/auth/me", tags=["Auth"])
def get_me(current_user: dict = Depends(get_current_user)):
    return current_user


@app.get("/api/users", tags=["Auth"])
def list_users(
    role: Optional[str] = None,
    current_user: dict = Depends(require_roles("admin", "facility_manager", "supervisor")),
    db: Session = Depends(get_db),
):
    if role:
        rows = db.execute(
            text("SELECT user_id, name, email, role, is_active, created_at FROM users WHERE role = :role ORDER BY user_id"),
            {"role": role},
        ).mappings().all()
    else:
        rows = db.execute(
            text("SELECT user_id, name, email, role, is_active, created_at FROM users ORDER BY user_id")
        ).mappings().all()
    return list(rows)


# -------------------- Bins --------------------
@app.post("/api/bins", status_code=201, tags=["Bins"])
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


@app.get("/api/bins", tags=["Bins"])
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


@app.get("/api/bins/{bin_id}/history", tags=["Bins"])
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


# -------------------- Devices & Telemetry --------------------
@app.post("/api/devices/register", status_code=201, tags=["Devices"])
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


@app.post("/api/devices/readings", tags=["Devices"])
async def ingest_sensor_reading(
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
            fault_alert = handle_sensor_fault(
                db, payload.device_id, payload.bin_id, f"Abnormal distance: {distance_cm} cm"
            )
            db.commit()
            if fault_alert:
                await ws_manager.broadcast(
                    {
                        "event": "alert_created",
                        "bin_id": payload.bin_id,
                        "alert_type": "sensor_fault",
                        "message": fault_alert["message"],
                    }
                )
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
        text("UPDATE devices SET status = 'online', last_seen_at = :recorded_at WHERE device_id = :device_id"),
        {"device_id": payload.device_id, "recorded_at": recorded_at},
    )

    automation_result = evaluate_sensor_events(db, payload.bin_id, fill_pct, payload.sensors.battery_percentage)
    db.commit()

    await ws_manager.broadcast(
        {
            "event": "sensor_update",
            "bin_id": payload.bin_id,
            "fill_percentage": fill_pct,
            "battery_percentage": payload.sensors.battery_percentage,
            "condition": condition,
            "timestamp": recorded_at.isoformat(),
            "alerts_triggered": len(automation_result["created_alerts"]),
            "task_created_id": automation_result["created_task"]["task_id"]
            if automation_result["created_task"]
            else None,
            "verified_task_id": automation_result["verified_task_id"],
        }
    )

    return {
        "status": "stored",
        "bin_id": payload.bin_id,
        "fill_percentage": fill_pct,
        "condition": condition,
        "alerts_created": len(automation_result["created_alerts"]),
        "auto_task_id": automation_result["created_task"]["task_id"]
        if automation_result["created_task"]
        else None,
    }


@app.post("/api/devices/check-offline", tags=["Devices"])
def check_offline_devices(minutes: int = 15, db: Session = Depends(get_db)):
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    stale_devices = db.execute(
        text("""
            SELECT device_id, bin_id FROM devices
            WHERE is_active = TRUE
              AND status = 'online'
              AND last_seen_at IS NOT NULL
              AND last_seen_at < :cutoff
        """),
        {"cutoff": cutoff},
    ).mappings().all()

    marked_offline = []
    for dev in stale_devices:
        db.execute(
            text("UPDATE devices SET status = 'offline' WHERE device_id = :device_id"),
            {"device_id": dev["device_id"]},
        )
        if dev["bin_id"]:
            create_alert_if_not_active(
                db,
                dev["bin_id"],
                "offline",
                "high",
                f"Device {dev['device_id']} on bin {dev['bin_id']} has been offline for over {minutes} minutes.",
            )
        marked_offline.append(dev["device_id"])

    db.commit()
    return {"checked_threshold_minutes": minutes, "marked_offline": marked_offline}


# -------------------- Alerts --------------------
@app.get("/api/alerts", tags=["Alerts"])
def list_alerts(status: Optional[str] = None, db: Session = Depends(get_db)):
    if status:
        rows = db.execute(
            text("""
                SELECT a.*, b.name AS bin_name, b.location
                FROM alerts a
                JOIN bins b ON a.bin_id = b.bin_id
                WHERE a.status = :status
                ORDER BY a.created_at DESC
            """),
            {"status": status},
        ).mappings().all()
    else:
        rows = db.execute(
            text("""
                SELECT a.*, b.name AS bin_name, b.location
                FROM alerts a
                JOIN bins b ON a.bin_id = b.bin_id
                ORDER BY a.created_at DESC
                LIMIT 100
            """)
        ).mappings().all()
    return list(rows)


@app.patch("/api/alerts/{alert_id}/acknowledge", tags=["Alerts"])
def acknowledge_alert(
    alert_id: int,
    current_user: dict = Depends(require_roles("admin", "facility_manager", "supervisor")),
    db: Session = Depends(get_db),
):
    row = db.execute(
        text("""
            UPDATE alerts
            SET status = 'acknowledged', acknowledged_by = :user_id
            WHERE alert_id = :alert_id AND status = 'active'
            RETURNING alert_id, bin_id, status, acknowledged_by
        """),
        {"alert_id": alert_id, "user_id": current_user["user_id"]},
    ).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Active alert not found")
    db.commit()
    return dict(row)


@app.patch("/api/alerts/{alert_id}/resolve", tags=["Alerts"])
def resolve_alert(
    alert_id: int,
    current_user: dict = Depends(require_roles("admin", "facility_manager", "supervisor")),
    db: Session = Depends(get_db),
):
    row = db.execute(
        text("""
            UPDATE alerts
            SET status = 'resolved', resolved_at = :now
            WHERE alert_id = :alert_id AND status != 'resolved'
            RETURNING alert_id, bin_id, status, resolved_at
        """),
        {"alert_id": alert_id, "now": datetime.now(timezone.utc)},
    ).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Open alert not found")
    db.commit()
    return dict(row)


# -------------------- Collection Tasks --------------------
@app.get("/api/tasks", tags=["Tasks"])
def list_tasks(
    status: Optional[str] = None,
    employee_id: Optional[int] = None,
    db: Session = Depends(get_db),
):
    query = """
        SELECT t.*, b.name AS bin_name, b.location, u.name AS employee_name
        FROM collection_tasks t
        JOIN bins b ON t.bin_id = b.bin_id
        LEFT JOIN users u ON t.assigned_employee_id = u.user_id
        WHERE 1=1
    """
    params = {}
    if status:
        query += " AND t.status = :status"
        params["status"] = status
    if employee_id is not None:
        query += " AND t.assigned_employee_id = :employee_id"
        params["employee_id"] = employee_id
    query += " ORDER BY t.assigned_at DESC LIMIT 100"

    rows = db.execute(text(query), params).mappings().all()
    return list(rows)


@app.post("/api/tasks", status_code=201, tags=["Tasks"])
async def create_task_manual(
    payload: TaskCreate,
    current_user: dict = Depends(require_roles("admin", "facility_manager", "supervisor")),
    db: Session = Depends(get_db),
):
    active_task = db.execute(
        text("""
            SELECT task_id FROM collection_tasks
            WHERE bin_id = :bin_id AND status IN ('Assigned', 'Accepted', 'In Progress')
        """),
        {"bin_id": payload.bin_id},
    ).first()
    if active_task:
        raise HTTPException(status_code=409, detail="An active collection task already exists for this bin")

    row = db.execute(
        text("""
            INSERT INTO collection_tasks (bin_id, assigned_employee_id, priority, status)
            VALUES (:bin_id, :employee_id, :priority, 'Assigned')
            RETURNING task_id, bin_id, assigned_employee_id, priority, status, assigned_at
        """),
        {
            "bin_id": payload.bin_id,
            "employee_id": payload.assigned_employee_id,
            "priority": payload.priority,
        },
    ).mappings().first()
    db.commit()

    await ws_manager.broadcast({"event": "task_created", "task_id": row["task_id"], "bin_id": payload.bin_id})
    return dict(row)


@app.patch("/api/tasks/{task_id}/status", tags=["Tasks"])
async def update_task_status(
    task_id: int,
    payload: TaskStatusUpdate,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    task = db.execute(
        text("SELECT task_id, bin_id, assigned_employee_id, status FROM collection_tasks WHERE task_id = :task_id"),
        {"task_id": task_id},
    ).mappings().first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    if payload.status not in VALID_TASK_TRANSITIONS[task["status"]]:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid transition from '{task['status']}' to '{payload.status}'",
        )

    now = datetime.now(timezone.utc)
    if payload.status == "Collected":
        db.execute(
            text("UPDATE collection_tasks SET status = 'Collected', completed_at = :now WHERE task_id = :task_id"),
            {"task_id": task_id, "now": now},
        )
        db.execute(
            text("""
                INSERT INTO collection_history (task_id, bin_id, employee_id, completed_at, photo_url, sensor_verified)
                VALUES (:task_id, :bin_id, :employee_id, :now, :photo_url, FALSE)
            """),
            {
                "task_id": task_id,
                "bin_id": task["bin_id"],
                "employee_id": current_user["user_id"],
                "now": now,
                "photo_url": payload.photo_url,
            },
        )
    else:
        db.execute(
            text("UPDATE collection_tasks SET status = :status WHERE task_id = :task_id"),
            {"status": payload.status, "task_id": task_id},
        )

    db.commit()
    await ws_manager.broadcast(
        {"event": "task_updated", "task_id": task_id, "bin_id": task["bin_id"], "status": payload.status}
    )
    return {"task_id": task_id, "bin_id": task["bin_id"], "status": payload.status}


# -------------------- Real-Time WebSocket --------------------
@app.websocket("/ws/live")
async def live_updates(websocket: WebSocket):
    await ws_manager.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
