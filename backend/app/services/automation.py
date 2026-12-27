from datetime import datetime, timezone
from typing import List, Optional
from sqlalchemy import text
from sqlalchemy.orm import Session


def create_alert_if_not_active(
    db: Session,
    bin_id: str,
    alert_type: str,
    priority: str,
    message: str,
) -> Optional[dict]:
    existing = db.execute(
        text("""
            SELECT alert_id FROM alerts
            WHERE bin_id = :bin_id
              AND alert_type = :alert_type
              AND status IN ('active', 'acknowledged')
            LIMIT 1
        """),
        {"bin_id": bin_id, "alert_type": alert_type},
    ).first()

    if existing:
        return None

    row = db.execute(
        text("""
            INSERT INTO alerts (bin_id, alert_type, priority, status, message)
            VALUES (:bin_id, :alert_type, :priority, 'active', :message)
            RETURNING alert_id, bin_id, alert_type, priority, status, message, created_at
        """),
        {
            "bin_id": bin_id,
            "alert_type": alert_type,
            "priority": priority,
            "message": message,
        },
    ).mappings().first()

    return dict(row) if row else None


def resolve_alerts_by_type(db: Session, bin_id: str, alert_types: List[str]) -> None:
    now = datetime.now(timezone.utc)
    for alert_type in alert_types:
        db.execute(
            text("""
                UPDATE alerts
                SET status = 'resolved', resolved_at = :now
                WHERE bin_id = :bin_id
                  AND alert_type = :alert_type
                  AND status IN ('active', 'acknowledged')
            """),
            {"bin_id": bin_id, "alert_type": alert_type, "now": now},
        )


def auto_create_task_for_bin(
    db: Session, bin_id: str, priority: str = "critical"
) -> Optional[dict]:
    active_task = db.execute(
        text("""
            SELECT task_id FROM collection_tasks
            WHERE bin_id = :bin_id
              AND status IN ('Assigned', 'Accepted', 'In Progress')
            LIMIT 1
        """),
        {"bin_id": bin_id},
    ).first()

    if active_task:
        return None

    # Pick the active employee with the fewest open tasks
    employee = db.execute(
        text("""
            SELECT u.user_id
            FROM users u
            LEFT JOIN collection_tasks t
              ON u.user_id = t.assigned_employee_id
             AND t.status IN ('Assigned', 'Accepted', 'In Progress')
            WHERE u.role = 'employee' AND u.is_active = TRUE
            GROUP BY u.user_id
            ORDER BY COUNT(t.task_id) ASC, u.user_id ASC
            LIMIT 1
        """)
    ).first()

    employee_id = employee[0] if employee else None

    task = db.execute(
        text("""
            INSERT INTO collection_tasks (bin_id, assigned_employee_id, priority, status)
            VALUES (:bin_id, :employee_id, :priority, 'Assigned')
            RETURNING task_id, bin_id, assigned_employee_id, priority, status, assigned_at
        """),
        {"bin_id": bin_id, "employee_id": employee_id, "priority": priority},
    ).mappings().first()

    if employee_id and task:
        db.execute(
            text("""
                INSERT INTO notifications (recipient_id, message, notification_type, delivery_status)
                VALUES (:recipient_id, :message, 'task_assigned', 'pending')
            """),
            {
                "recipient_id": employee_id,
                "message": f"New {priority} collection task assigned for bin {bin_id}.",
            },
        )

    return dict(task) if task else None


def evaluate_sensor_events(
    db: Session,
    bin_id: str,
    fill_pct: float,
    battery_pct: Optional[float],
) -> dict:
    created_alerts = []
    created_task = None
    verified_task_id = None

    # 1. Fill level alerts and auto-task creation
    if fill_pct >= 90:
        alert = create_alert_if_not_active(
            db,
            bin_id,
            "critical_fill",
            "critical",
            f"Bin {bin_id} reached critical fill level ({fill_pct}%).",
        )
        if alert:
            created_alerts.append(alert)
        created_task = auto_create_task_for_bin(db, bin_id, priority="critical")
    elif fill_pct >= 80:
        alert = create_alert_if_not_active(
            db,
            bin_id,
            "high_fill",
            "high",
            f"Bin {bin_id} reached high fill level ({fill_pct}%).",
        )
        if alert:
            created_alerts.append(alert)
    elif fill_pct < 30:
        # Bin has been emptied -> resolve fill alerts and auto-verify Collected tasks
        resolve_alerts_by_type(db, bin_id, ["high_fill", "critical_fill"])
        collected_task = db.execute(
            text("""
                SELECT task_id FROM collection_tasks
                WHERE bin_id = :bin_id AND status = 'Collected'
                ORDER BY completed_at DESC
                LIMIT 1
            """),
            {"bin_id": bin_id},
        ).first()

        if collected_task:
            verified_task_id = collected_task[0]
            db.execute(
                text("UPDATE collection_tasks SET status = 'Verified' WHERE task_id = :task_id"),
                {"task_id": verified_task_id},
            )
            db.execute(
                text("""
                    UPDATE collection_history
                    SET sensor_verified = TRUE, verified_fill_percentage = :fill_pct
                    WHERE task_id = :task_id
                """),
                {"task_id": verified_task_id, "fill_pct": fill_pct},
            )

    # 2. Low battery alert
    if battery_pct is not None:
        if battery_pct < 20:
            alert = create_alert_if_not_active(
                db,
                bin_id,
                "low_battery",
                "medium",
                f"Bin {bin_id} battery is low ({battery_pct}%).",
            )
            if alert:
                created_alerts.append(alert)
        elif battery_pct >= 30:
            resolve_alerts_by_type(db, bin_id, ["low_battery"])

    return {
        "created_alerts": created_alerts,
        "created_task": created_task,
        "verified_task_id": verified_task_id,
    }


def handle_sensor_fault(
    db: Session, device_id: str, bin_id: str, details: str
) -> Optional[dict]:
    now = datetime.now(timezone.utc)
    db.execute(
        text("""
            INSERT INTO device_logs (device_id, event_type, details)
            VALUES (:device_id, 'sensor_fault', :details)
        """),
        {"device_id": device_id, "details": details},
    )
    db.execute(
        text("UPDATE devices SET status = 'fault', last_seen_at = :now WHERE device_id = :device_id"),
        {"device_id": device_id, "now": now},
    )
    db.execute(
        text("UPDATE bin_status SET condition = 'fault', last_updated = :now WHERE bin_id = :bin_id"),
        {"bin_id": bin_id, "now": now},
    )
    return create_alert_if_not_active(
        db,
        bin_id,
        "sensor_fault",
        "high",
        f"Sensor fault on {device_id} ({bin_id}): {details}",
    )
