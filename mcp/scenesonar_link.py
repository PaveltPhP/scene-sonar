#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Link to an already running Blender.

The BlenderMCP addon (MCP for Blender) listens on 127.0.0.1:9876 and executes one
JSON command at a time in Blender's main thread:

    {"type": "ping", "params": {}}
    {"type": "execute_code", "params": {"code": "..."}}

Reply: {"status": "success"|"error", "result": {...}, "message": "..."}.
For execute_code whatever the code prints comes in result["result"].

If Blender is not running, SceneSonar falls back to a headless run:
    blender -b scene.blend --python scenesonar_blender.py
"""
import json
import socket

HOST = "127.0.0.1"
PORT = 9876


def call(payload, host=HOST, port=PORT, timeout=1800):
    s = socket.create_connection((host, port), timeout=10)
    try:
        s.settimeout(timeout)
        s.sendall(json.dumps(payload).encode("utf-8"))
        buf = b""
        while True:
            try:
                data = s.recv(65536)
            except socket.timeout:
                raise RuntimeError("Blender did not answer within %s s" % timeout)
            if not data:
                break
            buf += data
            try:
                return json.loads(buf.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
        raise RuntimeError("Blender closed the connection without an answer")
    finally:
        try:
            s.close()
        except Exception:
            pass


def ping(timeout=5):
    try:
        r = call({"type": "ping", "params": {}}, timeout=timeout)
        return bool(r) and r.get("status") == "success"
    except Exception:
        return False


def execute(code, timeout=1800):
    r = call({"type": "execute_code", "params": {"code": code}}, timeout=timeout)
    if not r:
        raise RuntimeError("empty answer from Blender")
    if r.get("status") != "success":
        raise RuntimeError(str(r.get("message") or r)[:1200])
    return (r.get("result") or {}).get("result") or ""


def marker(text, prefix="@MIA "):
    """Last marker line printed by code running inside Blender."""
    for line in reversed((text or "").splitlines()):
        line = line.strip()
        if line.startswith(prefix):
            try:
                return json.loads(line[len(prefix):])
            except Exception:
                return None
    return None


if __name__ == "__main__":
    print("Blender at %s:%s - %s" % (HOST, PORT, "answers" if ping() else "silent"))
