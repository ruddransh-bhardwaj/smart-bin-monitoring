-- 1. Users
CREATE TABLE users (
    user_id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    email VARCHAR(150) UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role VARCHAR(30) NOT NULL CHECK (role IN ('admin', 'facility_manager', 'supervisor', 'employee')),
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 2. Bins
CREATE TABLE bins (
    bin_id VARCHAR(50) PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    location VARCHAR(200) NOT NULL,
    capacity_liters NUMERIC(8,2) NOT NULL DEFAULT 100.0,
    height_cm NUMERIC(6,2) NOT NULL DEFAULT 100.0,
    latitude DOUBLE PRECISION,
    longitude DOUBLE PRECISION,
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 3. Devices (ESP32 mapping)
CREATE TABLE devices (
    device_id VARCHAR(50) PRIMARY KEY,
    bin_id VARCHAR(50) UNIQUE REFERENCES bins(bin_id) ON DELETE SET NULL,
    api_key_hash TEXT NOT NULL,
    firmware_version VARCHAR(50) DEFAULT 'v1.0.0',
    status VARCHAR(20) NOT NULL DEFAULT 'offline' CHECK (status IN ('online', 'offline', 'fault')),
    is_active BOOLEAN DEFAULT TRUE,
    installed_at TIMESTAMPTZ DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ
);

-- 4. Sensor Readings (Historical)
CREATE TABLE sensor_readings (
    reading_id BIGSERIAL PRIMARY KEY,
    device_id VARCHAR(50) NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
    bin_id VARCHAR(50) NOT NULL REFERENCES bins(bin_id) ON DELETE CASCADE,
    distance_cm NUMERIC(6,2),
    fill_percentage NUMERIC(5,2) NOT NULL CHECK (fill_percentage >= 0 AND fill_percentage <= 100),
    battery_percentage NUMERIC(5,2),
    gas_level NUMERIC(8,2),
    temperature NUMERIC(5,2),
    humidity NUMERIC(5,2),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 5. Bin Status (Latest state lookup)
CREATE TABLE bin_status (
    bin_id VARCHAR(50) PRIMARY KEY REFERENCES bins(bin_id) ON DELETE CASCADE,
    latest_fill_percentage NUMERIC(5,2) NOT NULL DEFAULT 0,
    latest_battery_percentage NUMERIC(5,2),
    condition VARCHAR(20) NOT NULL DEFAULT 'normal' CHECK (condition IN ('normal', 'moderate', 'high', 'critical', 'fault')),
    last_updated TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 6. Alerts
CREATE TABLE alerts (
    alert_id SERIAL PRIMARY KEY,
    bin_id VARCHAR(50) NOT NULL REFERENCES bins(bin_id) ON DELETE CASCADE,
    alert_type VARCHAR(30) NOT NULL CHECK (alert_type IN ('high_fill', 'critical_fill', 'low_battery', 'offline', 'sensor_fault', 'maintenance')),
    priority VARCHAR(20) NOT NULL CHECK (priority IN ('low', 'medium', 'high', 'critical')),
    status VARCHAR(20) NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'acknowledged', 'resolved')),
    message TEXT,
    acknowledged_by INT REFERENCES users(user_id),
    created_at TIMESTAMPTZ DEFAULT NOW(),
    resolved_at TIMESTAMPTZ
);

-- 7. Collection Tasks
CREATE TABLE collection_tasks (
    task_id SERIAL PRIMARY KEY,
    bin_id VARCHAR(50) NOT NULL REFERENCES bins(bin_id) ON DELETE CASCADE,
    assigned_employee_id INT REFERENCES users(user_id),
    priority VARCHAR(20) NOT NULL DEFAULT 'normal' CHECK (priority IN ('low', 'normal', 'high', 'critical')),
    status VARCHAR(20) NOT NULL DEFAULT 'Assigned' CHECK (status IN ('Assigned', 'Accepted', 'In Progress', 'Collected', 'Verified')),
    assigned_at TIMESTAMPTZ DEFAULT NOW(),
    completed_at TIMESTAMPTZ
);

-- Prevent duplicate active collection tasks for the same bin
CREATE UNIQUE INDEX idx_unique_active_task_per_bin
ON collection_tasks (bin_id)
WHERE status IN ('Assigned', 'Accepted', 'In Progress');

-- 8. Collection History
CREATE TABLE collection_history (
    history_id SERIAL PRIMARY KEY,
    task_id INT REFERENCES collection_tasks(task_id) ON DELETE SET NULL,
    bin_id VARCHAR(50) NOT NULL REFERENCES bins(bin_id) ON DELETE CASCADE,
    employee_id INT REFERENCES users(user_id),
    completed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    photo_url TEXT,
    sensor_verified BOOLEAN DEFAULT FALSE,
    verified_fill_percentage NUMERIC(5,2)
);

-- 9. Maintenance Logs
CREATE TABLE maintenance_logs (
    log_id SERIAL PRIMARY KEY,
    bin_id VARCHAR(50) NOT NULL REFERENCES bins(bin_id) ON DELETE CASCADE,
    reported_by INT REFERENCES users(user_id),
    issue_description TEXT NOT NULL,
    photo_url TEXT,
    status VARCHAR(20) NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'in_progress', 'resolved')),
    created_at TIMESTAMPTZ DEFAULT NOW(),
    resolved_at TIMESTAMPTZ
);

-- 10. Notifications
CREATE TABLE notifications (
    notification_id SERIAL PRIMARY KEY,
    recipient_id INT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    message TEXT NOT NULL,
    notification_type VARCHAR(30) NOT NULL,
    delivery_status VARCHAR(20) DEFAULT 'pending' CHECK (delivery_status IN ('pending', 'sent', 'failed', 'read')),
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 11. Device Logs
CREATE TABLE device_logs (
    log_id BIGSERIAL PRIMARY KEY,
    device_id VARCHAR(50) NOT NULL REFERENCES devices(device_id) ON DELETE CASCADE,
    event_type VARCHAR(30) NOT NULL,
    details TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Performance Indexes
CREATE INDEX idx_sensor_readings_bin_time ON sensor_readings (bin_id, recorded_at DESC);
CREATE INDEX idx_alerts_status_bin ON alerts (status, bin_id);
CREATE INDEX idx_tasks_employee_status ON collection_tasks (assigned_employee_id, status);
CREATE INDEX idx_device_logs_device_time ON device_logs (device_id, created_at DESC);
