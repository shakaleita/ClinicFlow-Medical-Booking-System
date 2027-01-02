APP_TITLE = 'ClinicFlow'
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, field_validator
from typing import Any
import sqlite3, os
from contextlib import contextmanager
from pathlib import Path

DB = Path(os.environ.get("APP_DB", str(Path(__file__).parent / "app.db")))
app = FastAPI(title=APP_TITLE, version="0.3.0")

@contextmanager
def db():
    con = sqlite3.connect(DB, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()

def rows(cursor):
    return [dict(r) for r in cursor.fetchall()]

def setup(sql):
    with db() as con:
        con.executescript(sql)

@app.get("/api/health")
def health():
    return {"ok": True, "service": APP_TITLE}


setup("""CREATE TABLE IF NOT EXISTS appointments(id INTEGER PRIMARY KEY,patient TEXT NOT NULL,doctor TEXT NOT NULL,day TEXT NOT NULL,time TEXT NOT NULL,reason TEXT NOT NULL DEFAULT '',status TEXT NOT NULL DEFAULT 'Booked');CREATE UNIQUE INDEX IF NOT EXISTS unique_active_slot ON appointments(doctor,day,time) WHERE status='Booked';""")
class Appointment(BaseModel):
    patient:str
    doctor:str
    day:str
    time:str
    reason:str=""
    status:str="Booked"

    @field_validator('patient','doctor')
    @classmethod
    def tidy_name(cls,value:str):
        return clean_name(value)

def clean_name(value:str)->str:
    """Trim and collapse spaces so one person cannot occupy two slot identities."""
    return ' '.join(value.split())
@app.get('/api/items')
def items():
    with db() as c:return rows(c.execute('SELECT * FROM appointments ORDER BY day DESC,time DESC'))
@app.post('/api/items',status_code=201)
def create_item(a:Appointment):
    if not all([a.patient.strip(),a.doctor.strip(),a.day,a.time]):raise HTTPException(422,'Required appointment fields missing')
    verify_slot(a.day,a.time)
    try:
        with db() as c:
            cur=c.execute('INSERT INTO appointments(patient,doctor,day,time,reason,status) VALUES(?,?,?,?,?,?)',(a.patient,a.doctor,a.day,a.time,a.reason,'Booked'))
            return dict(c.execute('SELECT * FROM appointments WHERE id=?',(cur.lastrowid,)).fetchone())
    except sqlite3.IntegrityError:raise HTTPException(409,'Doctor already booked at this time')
@app.patch('/api/items/{item_id}')
def cancel(item_id:int):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        prior=c.execute("SELECT day,time FROM appointments WHERE id=? AND status='Booked'",(item_id,)).fetchone()
        cur=c.execute("UPDATE appointments SET status='Cancelled' WHERE id=? AND status='Booked'",(item_id,))
        if not cur.rowcount:raise HTTPException(404,'Active appointment not found')
        c.execute('INSERT INTO appointment_events(appointment_id,action,from_day,from_time) VALUES(?,?,?,?)',(item_id,'cancelled',prior['day'],prior['time']))
        return {'id':item_id,'status':'Cancelled'}
@app.get('/api/summary')
def summary():
    with db() as c:return rows(c.execute('SELECT status AS label, COUNT(*) AS value FROM appointments GROUP BY status'))


# v0.3: appointment availability and rescheduling
from datetime import date as _date
from datetime import time as _time

class Reschedule(BaseModel):
    day: str
    time: str

def verify_slot(day: str, slot: str):
    # Canonical formats are important: 10:00 and 10:00:00 must not occupy
    # separate unique index slots for the same doctor.
    import re
    if (not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day or "") or
        not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", slot or "")):
        raise HTTPException(422,'Use canonical date YYYY-MM-DD and time HH:MM')
    try:
        _date.fromisoformat(day)
        _time.fromisoformat(slot)
    except ValueError:
        raise HTTPException(422,'Use a valid calendar date and time')

@app.get('/api/availability')
def availability(doctor: str, day: str):
    verify_slot(day,'09:00')
    doctor=clean_name(doctor)
    if not doctor:
        raise HTTPException(422,'Doctor required')
    with db() as con:
        booked = con.execute("SELECT time FROM appointments WHERE doctor=? COLLATE NOCASE AND day=? AND status='Booked' ORDER BY time", (doctor,day))
        return {'doctor':doctor,'day':day,'booked_times':[r['time'] for r in booked]}

@app.patch('/api/reschedule/{item_id}')
def reschedule(item_id: int, slot: Reschedule):
    verify_slot(slot.day,slot.time)
    try:
        with db() as con:
            con.execute('BEGIN IMMEDIATE')
            existing=con.execute('SELECT * FROM appointments WHERE id=?',(item_id,)).fetchone()
            if not existing or existing['status']!='Booked':
                raise HTTPException(404,'Active appointment not found')
            con.execute('UPDATE appointments SET day=?,time=? WHERE id=?',(slot.day,slot.time,item_id))
            con.execute('INSERT INTO appointment_events(appointment_id,action,from_day,from_time,to_day,to_time) VALUES(?,?,?,?,?,?)',(item_id,'rescheduled',existing['day'],existing['time'],slot.day,slot.time))
            return dict(con.execute('SELECT * FROM appointments WHERE id=?',(item_id,)).fetchone())
    except sqlite3.IntegrityError:
        raise HTTPException(409,'Doctor already booked at this time')


setup("""CREATE TABLE IF NOT EXISTS appointment_events(
 id INTEGER PRIMARY KEY, appointment_id INTEGER NOT NULL, action TEXT NOT NULL,
 from_day TEXT, from_time TEXT, to_day TEXT, to_time TEXT,
 created_at TEXT DEFAULT CURRENT_TIMESTAMP);
 CREATE INDEX IF NOT EXISTS idx_appointment_events ON appointment_events(appointment_id,id);""")

@app.get('/api/appointments/{appointment_id}/history')
def appointment_history(appointment_id:int):
    with db() as con:
        if not con.execute('SELECT 1 FROM appointments WHERE id=?',(appointment_id,)).fetchone():
            raise HTTPException(404,'Appointment not found')
        return rows(con.execute('SELECT * FROM appointment_events WHERE appointment_id=? ORDER BY id',(appointment_id,)))

# Doctor names match regardless of capitals (ASCII letters). A database that already
# holds such duplicates keeps working; resolve them to turn the protection on.
try:
    setup("""CREATE UNIQUE INDEX IF NOT EXISTS unique_active_slot_nocase
        ON appointments(doctor COLLATE NOCASE,day,time) WHERE status='Booked';""")
except sqlite3.IntegrityError:
    import logging
    logging.getLogger(__name__).warning('Existing double bookings differ only by capitals; resolve them and restart')

from security import install_auth
install_auth(app,DB)
# Added after the auth guard so it wraps it: a browser must be able to read 401 and 429 replies.
app.add_middleware(CORSMiddleware, allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:5173").split(","), allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

from pydantic import Field
class AppointmentChange(BaseModel):
    id:int=Field(gt=0,strict=True)
    expected_day:str
    expected_time:str
    day:str
    time:str
class ScheduleBatch(BaseModel):
    changes:list[AppointmentChange]=Field(min_length=1,max_length=50)

@app.post('/api/appointments/batch-reschedule')
def batch_reschedule(payload:ScheduleBatch):
    if len({x.id for x in payload.changes})!=len(payload.changes):
        raise HTTPException(422,'Duplicate appointment ID')
    for item in payload.changes:
        verify_slot(item.expected_day,item.expected_time)
        verify_slot(item.day,item.time)
    try:
        with db() as con:
            con.execute('BEGIN IMMEDIATE')
            changed=0
            for item in payload.changes:
                old=con.execute('SELECT * FROM appointments WHERE id=?',(item.id,)).fetchone()
                if not old or old['status']!='Booked' or (old['day'],old['time'])!=(item.expected_day,item.expected_time):
                    raise HTTPException(409,'Appointment changed; refresh the schedule')
                if (item.day,item.time)==(old['day'],old['time']):continue
                con.execute('UPDATE appointments SET day=?,time=? WHERE id=?',(item.day,item.time,item.id))
                con.execute('INSERT INTO appointment_events(appointment_id,action,from_day,from_time,to_day,to_time) VALUES(?,?,?,?,?,?)',(item.id,'rescheduled',old['day'],old['time'],item.day,item.time))
                changed+=1
            return {'processed':len(payload.changes),'changed':changed}
    except sqlite3.IntegrityError:
        raise HTTPException(409,'A requested slot is occupied; no changes committed')
