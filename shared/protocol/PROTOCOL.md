# Wann (Jarvis Edition) — Kontrak Protokol JSON v1.0

Dokumen ini merupakan **Single Source of Truth** untuk seluruh komunikasi real-time melalui WebSocket antara **Mobile App (Flutter + Rive)**, **Relay Server (FastAPI)**, **Laptop Agent (Windows Python Service)**, dan **Browser Extension Bridge** dari **Tahap 1 hingga Tahap 6**.

Implementasi validasi Pydantic v2 yang mengikat spesifikasi ini berada di `shared/protocol/schema.py`.

---

## 1. Standar Envelope WebSocket

Setiap frame teks JSON yang dikirim melalui `/ws/agent` maupun `/ws/mobile` **wajib** dibungkus dalam envelope berikut:

```json
{
  "id": "b6d90218-6d71-4f8b-9843-7a502c0ef901",
  "type": "command.execute",
  "timestamp": "2026-12-27T02:36:22.125Z",
  "sender": "mobile",
  "device_id": "dev_94c8f2b10e434bc79b83d1419f70ea12",
  "payload": {}
}
```

### Aturan Envelope Ketat
| Field | Tipe | Aturan Validasi |
|---|---|---|
| `id` | `string (UUID)` | Wajib UUID valid (disarankan UUID v4 unik per pesan). |
| `type` | `string (enum)` | Salah satu dari 14 tipe pesan terdaftar pada v1.0. |
| `timestamp` | `string (ISO-8601)` | Wajib menyertakan zona waktu UTC (`Z` atau `+00:00`). |
| `sender` | `"mobile" \| "agent" \| "relay"` | Relay memverifikasi `sender` sesuai koneksi JWT aktif (anti-spoofing). |
| `device_id` | `string` | Wajib sama persis dengan klaim `device_id` di dalam JWT koneksi. |
| `payload` | `object` | Divalidasi ketat terhadap skema Pydantic spesifik berdasarkan `type` (`extra="forbid"`). |

---

## 2. Daftar Tipe Pesan & Kontrak Payload

### 2.1 Koneksi & Status

#### `system.heartbeat`
Digunakan oleh Mobile maupun Agent untuk menjaga koneksi WebSocket tetap hidup melewati reverse proxy cloud (Railway/Render/Fly.io) dan mengukur latensi RTT. Relay membalas langsung dengan `sender: "relay"` dan mengisi `pong_ts`.

```json
{
  "ping_ts": "2026-12-27T02:36:22.100Z",
  "pong_ts": "2026-12-27T02:36:22.104Z"
}
```

#### `agent.status`
Dikirim otomatis oleh Relay (`sender: "relay"`) ke Mobile secara real-time saat Laptop Agent terhubung (`online: true`) atau terputus (`online: false`).

```json
{
  "online": true,
  "last_seen": "2026-12-27T02:36:25.000Z",
  "hostname": "ASUS-WIN11"
}
```

#### `system.error`
Dikirim oleh Relay (`sender: "relay"`) apabila pesan gagal divalidasi, melanggar isolasi perangkat, atau perangkat tujuan sedang tidak online (`TARGET_OFFLINE`).

```json
{
  "code": "TARGET_OFFLINE",
  "message": "Paired laptop agent is currently offline.",
  "ref_id": "b6d90218-6d71-4f8b-9843-7a502c0ef901",
  "details": {
    "target_role": "agent",
    "online": false
  }
}
```

Kode error standar:
- `TARGET_OFFLINE`: Lawan bicara (`agent` atau `mobile`) dengan `device_id` yang sama sedang tidak terhubung.
- `INVALID_JSON`: Frame WebSocket bukan JSON objek yang valid.
- `VALIDATION_ERROR`: Envelope atau `payload` tidak memenuhi skema Pydantic v2.
- `DEVICE_MISMATCH`: `device_id` pada pesan berbeda dengan `device_id` milik JWT sesi.
- `INVALID_SENDER`: `sender` pada pesan tidak sesuai peran koneksi (`/ws/mobile` mencoba mengirim sebagai `agent` atau `relay`).
- `MESSAGE_TOO_LARGE`: Ukuran frame melebihi batas maksimum server.

---

### 2.2 Eksekusi Perintah & AI Tool Calling

#### `command.execute` (`mobile` -> `agent`)
Permintaan eksekusi tool dari tombol UI HP, AI Chat, atau perintah suara Jarvis (dengan status verifikasi Voiceprint).

```json
{
  "tool": "shell.run_powershell",
  "arguments": {
    "script": "Stop-Process -Name chrome -Force"
  },
  "requested_by": "ai_voice",
  "voice_verified": true
}
```
- `requested_by`: `"ui" | "ai_chat" | "ai_voice"`
- `voice_verified`: `boolean`

#### `command.result` (`agent` -> `mobile`)
Hasil eksekusi perintah dari Laptop Agent. `command_id` merujuk pada `id` envelope `command.execute`.

```json
{
  "command_id": "b6d90218-6d71-4f8b-9843-7a502c0ef901",
  "status": "pending_approval",
  "tier": 3,
  "message": "Perintah destruktif memerlukan persetujuan Slide-to-Approve di HP.",
  "data": {
    "approval_id": "apr_7c9a12"
  }
}
```
- `status`: `"ok" | "error" | "blocked" | "pending_approval"`
- `tier`: `0 | 1 | 2 | 3`
  - **Tier 0/1**: Read-only / aman (telemetri, volume, media play/pause) -> langsung dieksekusi.
  - **Tier 2**: Aksi sensitif menengah (buka/tutup aplikasi, kunci layar) -> butuh popup Tap Yes/No.
  - **Tier 3**: Aksi berisiko tinggi (eksekusi script/shell, hapus file, ubah proses) -> butuh Slide-to-Approve / Biometrik.

---

### 2.3 Human-in-the-Loop Approval

#### `approval.request` (`agent` -> `mobile`)
Memunculkan modal persetujuan interaktif di HP pengguna sebelum Laptop Agent mengeksekusi perintah Tier 2 atau Tier 3.

```json
{
  "approval_id": "apr_7c9a12",
  "command_id": "b6d90218-6d71-4f8b-9843-7a502c0ef901",
  "tier": 3,
  "summary": "Hentikan paksa seluruh proses Google Chrome",
  "command_preview": "Stop-Process -Name chrome -Force",
  "cwd": "C:\\Users\\dzakw",
  "code_snippet": "Stop-Process -Name chrome -Force",
  "expires_in_sec": 60
}
```
- `tier`: `2 | 3`
- `expires_in_sec`: `5..600` (default `60`)

#### `approval.response` (`mobile` -> `agent`)
Jawaban persetujuan dari pengguna HP.

```json
{
  "approval_id": "apr_7c9a12",
  "approved": true,
  "method": "biometric"
}
```
- `method`: `"tap" | "slide" | "biometric" | "timeout"`

---

### 2.4 Telemetry, Macro & Proaktif

#### `telemetry.update` (`agent` -> `mobile`)
Stream kondisi perangkat keras dan OS Windows untuk memperbarui HUD Rive Jarvis di HP.

```json
{
  "battery": 84,
  "charging": true,
  "cpu_percent": 23.5,
  "cpu_temp": 61.2,
  "ram_used_gb": 11.4,
  "ram_total_gb": 16.0,
  "volume": 45,
  "muted": false,
  "brightness": 70,
  "audio_output": "Speakers (Realtek Audio)",
  "active_app": "Visual Studio Code",
  "guard_mode": false,
  "laptop_locked": false
}
```

#### `step.progress` (`agent` -> `mobile`)
Pembaruan progres berurutan saat menjalankan workflow/makro multi-langkah.

```json
{
  "workflow_id": "wf_morning_dev",
  "title": "Menyiapkan Workspace Coding",
  "steps": [
    { "label": "Membuka Docker Desktop", "status": "done" },
    { "label": "Menjalankan VS Code", "status": "running" },
    { "label": "Membuka dokumentasi di Chrome", "status": "pending" }
  ]
}
```
- `steps[].status`: `"pending" | "running" | "done" | "error"`

#### `proactive.alert` (`agent` -> `mobile`)
Peringatan otonom dari Laptop Agent (mis. suhu CPU kritis, aktivitas webcam Guard Mode saat laptop ditinggal, baterai hampir habis) beserta aksi cepat opsional.

```json
{
  "alert_id": "alt_guard_01",
  "severity": "danger",
  "title": "Gerakan Terdeteksi pada Guard Mode",
  "body": "Percobaan input keyboard terdeteksi saat Guard Mode aktif.",
  "image_b64": null,
  "suggested_tool": "system.lock_workstation",
  "suggested_args": {}
}
```
- `severity`: `"info" | "warn" | "danger"`

---

### 2.5 Remote Input & WebRTC Live Screen Signaling (Tahap 5)

#### `input.event` (`mobile` -> `agent`)
Kontrol trackpad virtual dan keyboard jarak jauh saat sesi Live Screen aktif.

```json
{
  "kind": "mouse_move",
  "data": {
    "dx": 14,
    "dy": -8
  }
}
```
- `kind`: `"mouse_move" | "mouse_click" | "mouse_scroll" | "key_combo" | "type_text"`

#### `webrtc.offer` (`agent` <-> `mobile`)
```json
{
  "sdp": "v=0\r\no=- 46117314 2 IN IP4 127.0.0.1\r\n...",
  "type": "offer"
}
```

#### `webrtc.answer` (`mobile` <-> `agent`)
```json
{
  "sdp": "v=0\r\no=- 88192011 2 IN IP4 127.0.0.1\r\n...",
  "type": "answer"
}
```

#### `webrtc.ice_candidate` (`agent` <-> `mobile`)
```json
{
  "candidate": "candidate:842163049 1 udp 1677729535 203.0.113.10 54400 typ srflx ...",
  "sdp_mid": "0",
  "sdp_mline_index": 0
}
```

---

## 3. Diagram Alur Utama

### 3.1 Alur Device Pairing (QR Code + JWT)
```mermaid
sequenceDiagram
    participant Agent as Laptop Agent
    participant Relay as Relay Server
    participant Mobile as Mobile App (HP)

    Agent->>Relay: POST /api/v1/pair/init {hostname, os}
    Relay-->>Agent: {pair_code, pair_secret, agent_claim_token, qr_payload} (TTL 120s)
    Agent->>Agent: Tampilkan QR Code (qr_payload)
    Mobile->>Mobile: Scan QR Code
    Mobile->>Relay: POST /api/v1/pair/claim {pair_code, pair_secret, mobile_name}
    Relay->>Relay: Hanguskan pair_code, simpan paired_devices (SQLite), buat JWT HS256
    Relay-->>Mobile: {device_id, mobile_token, agent_token}
    Agent->>Relay: GET /api/v1/pair/poll/{pair_code} (Bearer agent_claim_token)
    Relay-->>Agent: {status: "claimed", device_id, agent_token, mobile_name}
    Agent->>Relay: WS /ws/agent?token=agent_token
    Mobile->>Relay: WS /ws/mobile?token=mobile_token
```

### 3.2 Alur Eksekusi Perintah Tier 3 (Human-in-the-Loop Approval)
```mermaid
sequenceDiagram
    participant Mobile as Mobile App
    participant Relay as Relay Server
    participant Agent as Laptop Agent

    Mobile->>Relay: command.execute (Tier 3 tool)
    Relay->>Agent: command.execute
    Agent->>Relay: approval.request (tier: 3, command_preview)
    Relay->>Mobile: approval.request
    Mobile->>Mobile: Slide-to-Approve + Biometrik
    Mobile->>Relay: approval.response (approved: true, method: "biometric")
    Relay->>Agent: approval.response
    Agent->>Agent: Eksekusi perintah Windows
    Agent->>Relay: command.result (status: "ok")
    Relay->>Mobile: command.result
```

---

## 4. Kebijakan Keamanan & Privasi Log

1. **Zero Payload Leakage di Relay Logs**: Relay dilarang mencetak isi `payload` sensitif (`type_text`, `image_b64`, `code_snippet`, `arguments`, SDP/ICE, maupun token JWT/pairing secret) ke `stdout` atau berkas log. Log hanya mencatat metadata (`type`, `sender`, `id` pesan).
2. **Kode WebSocket Close Standar**:
   - `4001`: Handshake ditolak (JWT tidak valid, kedaluwarsa, peran `sub` salah, atau `jti` telah dicabut).
   - `4003`: Sesi diputus paksa secara real-time akibat aktivasi **Panic Kill Switch** (`/api/v1/auth/revoke`).
