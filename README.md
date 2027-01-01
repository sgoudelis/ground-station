# Ground Station

[![Tests](https://github.com/sgoudelis/ground-station/actions/workflows/tests.yml/badge.svg)](https://github.com/sgoudelis/ground-station/actions/workflows/tests.yml) [![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0) [![Release](https://github.com/sgoudelis/ground-station/actions/workflows/release-from-images.yml/badge.svg?event=push)](https://github.com/sgoudelis/ground-station/actions/workflows/release-from-images.yml) [![Last Release](https://img.shields.io/github/release-date/sgoudelis/ground-station)](https://github.com/sgoudelis/ground-station/releases/latest) [![Last Commit](https://img.shields.io/github/last-commit/sgoudelis/ground-station)](https://github.com/sgoudelis/ground-station/commits/main) [![Sponsor](https://img.shields.io/badge/Sponsor-GitHub-%23EA4AAA?logo=githubsponsors)](https://github.com/sponsors/sgoudelis)
[![Stars](https://img.shields.io/github/stars/sgoudelis/ground-station?style=flat&color=yellow)](https://github.com/sgoudelis/ground-station/stargazers)
[![Issues closed](https://img.shields.io/github/issues-closed/sgoudelis/ground-station?color=success&label=issues%20closed)](https://github.com/sgoudelis/ground-station/issues?q=is%3Aissue+is%3Aclosed)
[![Pull requests closed](https://img.shields.io/github/issues-pr-closed/sgoudelis/ground-station?color=success&label=pull%20requests%20closed)](https://github.com/sgoudelis/ground-station/pulls?q=is%3Apr+is%3Aclosed)


**Ground Station is an open-source, browser-based application for tracking satellites and celestial targets,
controlling station hardware, and receiving, decoding, and recording SDR signals.** Built for amateur radio
operators, satellite enthusiasts, and researchers, it brings orbit visualization, multi-target tracking consoles,
SDR waterfall analysis, packet and telemetry decoding, scheduled observations, and hardware management into a
single web interface.

## Getting Started

[Latest release](https://github.com/sgoudelis/ground-station/releases/latest) · [Linux / Docker](docs/INSTALLATION.md) · [Windows 11](docs/WINDOWS.md) · [Build from source](docs/BUILDING.md) · [Development & testing](DEVELOPMENT.md)

## Recent Releases

* **v0.9.1 (2027-01-01):** Optional OpenID Connect single sign-on arrives with provider settings, account linking, and hardened sign-in throttling, alongside a built-in synthetic SDR receiver for testing without hardware. The waterfall gains a paced update rate, and the performance dialog now reports sample loss and recording gaps. Decoders add plain AX.25 and AX100 framing plus a dedicated SSTV Wraase SC2-180 layout, while the legacy Morse, APT, and Geoscan image decoders were removed; SDR workers across RTL-SDR, Airspy, UHD, rtl_tcp, and SoapySDR gained gain, Bias-T, retune, and stream-recovery fixes. IQ transport now uses shared-memory rings with faster DSP decimation, and the Docker image can trust named reverse proxies through GS_TRUSTED_PROXIES. Thanks to [wh1t3f1r3](https://github.com/wh1t3f1r3) for an extensive collection of performance improvements and bug fixes, and to [courtneyldickenson](https://github.com/courtneyldickenson) for adding OpenID Connect sign-in, account linking, and sign-in provider support.
* **v0.9.0 (2026-11-30):** Dialogs now travel with routed navigation across the app, the waterfall gained SDR palette colormaps, and remote SoapySDR receivers can choose their stream transport. Local USB driver probing is now isolated from remote servers, and tracker state refreshes when hardware is released. Documentation expanded with installation and build guides, plus Windows guides for Docker/WSL setup, USB SDR drivers, and troubleshooting.
* **v0.8.32 (2026-11-25):** Narrow LoRa modes now size the receiver filter by physical occupied bandwidth instead of the nominal rate, keeping the full signal inside the passband.
* **v0.8.31 (2026-11-25):** The waterfall gained a bandwidth ruler overlay, recordings can drop their IQ file once the waterfall is generated, and external calendar feeds are now polled strictly hourly.
* **v0.8.30 (2026-11-24):** The rotator can now be parked straight from the manual control dialog, and calendar events follow your preferred timezone while past events dim as they age without losing their status colors.
* **v0.8.29 (2026-11-23):** Calendar arrives in the sidebar with external event feeds featuring persisted consent, feed settings with manual refresh, activity filters with icons, source attribution, and known-start handling for partial events; sync status now tolerates upstream outages and logs failures safely. Pass times are computed again for single observations, the continuous tab shows running counts, the Packet Map gained an aircraft lift guide line, and celestial target requests retry on lost ACKs.
* **v0.8.28 (2026-11-19):** Docker images now require a patched nginx with the USN-9159-1 fixes for CVE-2026-123007, a critical HTTP/2 flaw that can allow unauthenticated remote code execution. Pass selection is now skipped for past observations, and satellite events read as announcements. Greek buttons capitalize correctly in JavaScript while keeping their tonos, and the Ground Station brand remains untranslated.
* **v0.8.27 (2026-11-17):** File browsing gained customizable table columns with persisted selections, and the Packet Map now reports flight speed in km/h with a persisted unit choice. Interface localization expanded across decoded packet, GNSS, pass timeline, and status labels, backed by new locale coverage guards and correct Greek tonos on capital initials. Waterfall overlays now stay aligned with a zoomed viewport, stale decoder labels no longer survive VFO changes, retired tracker statistics and rate history are cleaned up, and the setup feedback disclosure dialog is properly labelled.
* **v0.8.26 (2026-11-12):** Added an opt-in installation census with disclosed country inference, a dedicated settings card, and localized controls, and grouped system pages with routed maintenance tabs for clearer navigation. Chinese translations are now complete, thanks to a community contribution, and schedule regeneration no longer discards observations that have already started.
* **v0.8.25 (2026-11-11):** This release adds live aircraft tracking with ADS-B decoding, flight instruments, playback, and altitude-aware map markers; radiosonde decoding with multi-frame RS41 parsing and per-serial capture grouping; and Meshtastic decoding with regional tuning ranges and node mapping. APRS stations gained info panels, symbol rendering, and packet history, and the Packet Map moved to MapLibre with a live mode, transmitter context actions, and column management. The waterfall gained SDR detachment with background streaming, independent receiving sessions, Soapy server management with manual probing, and Bias-T voltage safeguards, while continuous observations can now be created from live sessions and managed persistently. Manual rotator control arrived with floating draggable controls and tracker handoff, file browsing gained type-based purging and telemetry status badges, and the app adopted new Meridian branding alongside rebuilt satellite icons.

## Screenshots

<div align="center">

### Earth View
<p>
  <img src="frontend/public/ground-station - desktop - earth view - eshail selected.png" alt="Earth view with ES'HAIL 2 selected (desktop)" height="300"/>
  &nbsp;&nbsp;&nbsp;
  <img src="frontend/public/ground-station - mobile - earth view - eshail selected.png" alt="Earth view with ES'HAIL 2 selected on mobile" height="300"/>
</p>

*Earth view with ES'HAIL 2 selected, showing satellite coverage and real-time group status on desktop and mobile*

---

### Celestial View
<p>
  <img src="frontend/public/ground-station - desktop - celestial page - io selected.png" alt="Celestial page with Io selected (desktop)" height="300"/>
  &nbsp;&nbsp;&nbsp;
  <img src="frontend/public/ground-station - mobile - celestial page - io selected.png" alt="Celestial page with Io selected on mobile" height="300"/>
</p>

*Celestial page with Io selected, showing its trajectory alongside monitored celestial targets on desktop and mobile*

---

### Login Screen
<p>
  <img src="frontend/public/ground station - login screen.png" alt="Ground Station login screen (desktop)" height="300"/>
  &nbsp;&nbsp;&nbsp;
  <img src="frontend/public/ground station - login - mobile.jpg" alt="Ground Station login screen on mobile" height="300"/>
</p>

*Login screen for user authentication before accessing the Ground Station interface*

---

### Multi-Target Tracking Console
<p>
  <img src="frontend/public/ground-station - desktop - tracking page - ISS tracking - hardware connected.png" alt="ISS tracking with rotator and radio hardware connected (desktop)" height="300"/>
  &nbsp;&nbsp;&nbsp;
  <img src="frontend/public/ground-station - mobile - tracking page - ISS tracking - hardware connected.png" alt="ISS tracking with hardware connected on mobile" height="300"/>
</p>

*Multi-target tracking console focused on ISS with connected rotator and radio hardware, live telemetry, and pass predictions on desktop and mobile*

---

### Map Page — ADS-B Aircraft
<p>
  <img src="frontend/public/ground-station - desktop - map page - adsb aircraft.png" alt="Map page showing ADS-B aircraft positions and flight instruments (desktop)" height="300"/>
  &nbsp;&nbsp;&nbsp;
  <img src="frontend/public/ground-station - mobile - map page - adsb aircraft.png" alt="Map page showing ADS-B aircraft positions on mobile" height="300"/>
</p>

*Map page showing live ADS-B aircraft positions on desktop and mobile, with aircraft details and flight instruments in the desktop view*

---

### Map Page — Radiosondes
<img src="frontend/public/ground-station - desktop - map page - radiosonde with manual rotator control dialog.png" alt="Map page showing radiosonde positions, telemetry, and manual rotator controls (desktop)" width="450"/>

*Radiosonde map with live telemetry and manual rotator control*

---

### SDR Waterfall View
<img src="frontend/public/ground station - waterfall page - transcription - iss.png" alt="Waterfall view with live transcription" width="450"/>

*Waterfall view with live transcription overlay during active satellite communication*

---

### Waterfall Packet Decoding (GMSK)
<img src="frontend/public/ground station - waterfall page - receiving GMSK and decoding with two VFOs.png" alt="Waterfall packet decoding view with GMSK and two VFOs" width="450"/>

*Waterfall view receiving GMSK and decoding with two VFOs*

---

### Waterfall Radiosonde Decoding
<img src="frontend/public/ground-station - desktop - waterfall page - decoding radiosondes.png" alt="Waterfall view decoding radiosonde signals with multiple VFOs and decoded packets (desktop)" width="450"/>

*Waterfall view receiving and decoding radiosonde signals with multiple VFOs*

---

### Telemetry Packet Viewer (Hex + ASCII)
<img src="frontend/public/ground station - packet viewer - as hexascii.png" alt="Telemetry packet viewer with hex and ASCII columns" width="450"/>

*Packet viewer showing telemetry payload bytes in hex with ASCII side-by-side*

---

### Orbital Data Synchronization
<img src="frontend/public/ground-station - desktop - orbital data sync page.png" alt="Orbital data synchronization page showing progress and added, modified, and removed items" width="450"/>

*Orbital data sync with synchronization progress and satellite and transmitter updates*

---

### SDR Hardware Management
<img src="frontend/public/ground-station - desktop - hardware page - add sdr dialog.png" alt="Add SDR dialog with remote SoapySDR discovery, device probing, and antenna port labels" width="450"/>

*Add SDR dialog for discovering and configuring radio devices*

---

### File Browser & Decoders
<img src="frontend/public/ground station - file browser - weather images - decoded packets - recorded transcriptions.png" alt="File browser with decoded outputs and transcriptions" width="450"/>

*File browser view showing decoded weather images, packet outputs, and saved transcriptions*

---

### Scheduler — Monitored Satellites
<img src="frontend/public/ground-station - desktop - scheduler page - monitored satellites.png" alt="Scheduler page showing monitored satellites, hardware, and observation tasks" width="450"/>

*Monitored satellites with hardware and tasks configured for automatic observations*

---

### DSP Topology & Performance
<img src="frontend/public/ground station - dsp topology - performance.png" alt="DSP topology and performance view" width="450"/>

*Chain of threads and processes IQ samples pass through, showing performance and data flow across the DSP pipeline*

---

</div>

## Key Features

*   **Real-time Orbit Tracking:** Track Earth-orbiting targets using Skyfield/SGP4 propagation from stored orbital elements.
*   **Configurable Orbital Sources + Metadata Enrichment:** Sync orbital data from configured sources (default CelesTrak feeds) and enrich satellites/transmitters from SatNOGS APIs.
*   **Multi-Target Tracker Instances:** Run multiple tracker instances in parallel (`target-N` slots), each with independent runtime state.
*   **Automated Antenna Rotator Control:** Drive connected rotators with continuous az/el updates, limit checks, and anti-thrashing retarget logic.
*   **Rig Control with Doppler Correction:** Control compatible rigs (rigctld/Hamlib paths) with RX/TX Doppler-corrected tuning during tracking.
*   **SDR Hardware Support:** RTL-SDR (USB/rtl_tcp), MiriSDR (through SoapyMiri), SoapySDR (local/remote), UHD/USRP, plus a virtual SigMF Playback SDR.
*   **Live DSP Pipeline:** Stream IQ to FFT/waterfall, demodulators, decoders, recorders, and browser consumers through queue-based worker orchestration.
*   **Background Reception:** Enable **Keep receiving in background** in the waterfall's **SDR** accordion to retain VFOs, decoders, and recordings after pressing **Stop** or closing the tab. Unattended VFOs hold their last frequency without Doppler updates. The first user to JOIN adopts the running observation; other viewers keep independent VFOs and can use **Take control** when it becomes unattended. To end an observation, uncheck **Keep receiving in background** before pressing **Stop**; other SDR participants can continue receiving. Background reception lasts until stopped or the backend shuts down; it does not resume automatically after a backend restart.
*   **IQ Recording (SigMF):** Record IQ as `.sigmf-data` + `.sigmf-meta` with center frequency, sample rate, session stats, and target satellite metadata.
*   **SigMF Playback:** Replay recorded IQ through the same processing pipeline used for live SDR operation.
*   **Data Decoding + Framing Protocols:** Supported decoder paths include SSTV, APRS, FSK, GFSK, GMSK, BPSK, and GNSS, with AX.25/USP/GEOSCAN framing support in the packet pipelines.
*   **Radiosonde Telemetry:** Automatic RS41, DFM and M10/M20 detection and decoding from the selected VFO, with binary frames, JSON telemetry and live packet display.
*   **APRS Packet Decoding:** Dedicated raw-IQ APRS decoding with integrated NBFM/Bell 202 demodulation, AX.25 parsing, batch-boundary recovery, and decoded packet/metadata output files.
*   **Transcription Services:** Demodulated-audio transcription via Gemini Live, Deepgram, or Parakeet, with optional translation and file output under `backend/data/transcriptions/`.
*   **Scheduled Observations:** APScheduler-driven AOS/LOS orchestration for automatic start/stop of tracking, SDR, decoding, recording, and transcription tasks.
*   **SatDump Post-Processing:** Optional SatDump processing for IQ recordings, including METEOR LRPT/HRPT pipelines.
*   **Performance Monitoring:** Live pipeline metrics (queue utilization, throughput, drops, and component health) streamed to the frontend.
*   **Responsive Web Interface:** Material-UI + Socket.IO frontend for desktop, tablet, and mobile operation.
*   **Authentication + User Management:** Built-in login screen with role-based access control for two user types: admins and operators.
*   **Interactive Solar System View:** Dedicated Solar System page with live orbital context for planets and other supported bodies.
*   **Celestial Body + Mission Targeting:** Track selected solar-system bodies and deep-space mission targets through NASA/JPL Horizons-backed vectors.

## Scheduled Observations & Automated Pass Recording

Ground Station includes a comprehensive automated observation system that can schedule and execute satellite passes without user intervention:

*   **Monitored Satellites:** Define satellite monitoring templates with hardware configurations, signal parameters, and task definitions. The system automatically generates scheduled observations for all qualifying passes.
*   **Automated Pass Scheduling:** Automatically calculate and schedule upcoming satellite passes based on configurable criteria (minimum elevation, lookahead window). The scheduler uses APScheduler to trigger observations at AOS (Acquisition of Signal) and stop at LOS (Loss of Signal).
*   **Flexible Task Composition:** Each observation can include multiple concurrent tasks: IQ recording (SigMF format), audio recording (WAV), protocol decoding (AFSK, GMSK, SSTV), and optional AI transcription.
*   **Hardware Orchestration:** Automatically controls SDR devices, antenna rotators (with satellite tracking), and rigs (with Doppler correction) during scheduled observations.
*   **Live Observation Capability:** Users can observe any automated pass in real-time through the web interface - view the spectrum waterfall, listen to demodulated audio, and watch live decoder output. When using the same SDR as an automated observation, users can monitor without interference, but be aware that changing the SDR's center frequency or bandwidth will affect the ongoing observation.
*   **Multi-SDR Observing:** Automated observations can run on one SDR while additional SDRs record, decode, and listen to the same pass in parallel.
*   **Status Management:** Real-time observation status tracking (scheduled, running, completed, failed, cancelled, missed) with automatic cleanup of old completed observations.
*   **Session Management:** Automated observations run in isolated internal VFO sessions (namespace: "internal:<observation_id>"). When using different SDRs, user sessions and automated observations operate completely independently without any interference.

## Architecture
<a id="arch-v1"></a>

The Ground Station application is composed of a frontend, a backend, and a set of worker processes.

### High-Level System Architecture

```mermaid
flowchart TB
    %% Cache buster: v5-20251115-updated
    %% Frontend Layer
    A[Frontend: React + Redux + MUI<br/>- Real-time UI updates<br/>- State management<br/>- Interactive satellite maps<br/>- Spectrum & waterfall display<br/>- Audio playback & recording<br/>- IQ recording & playback controls<br/>- Decoder monitoring & output display]

    %% Backend Layer
    B[Backend: FastAPI + Socket.IO<br/>- WebSocket connections<br/>- Worker process management<br/>- Database operations<br/>- TLE data fetching<br/>- Recording & file management<br/>- Decoder lifecycle management]

    %% Worker Layer
    subgraph Workers["Worker Processes"]
        direction TB
        W1[Tracker Supervisor + Tracker Instances<br/>- One tracker instance per rotator<br/>- Antenna rotator control<br/>- Rig/radio control<br/>- Real-time tracking calculations<br/>- Hardware state management]
        W2[SDR IQ Acquisition<br/>- Raw IQ sample streaming<br/>- IQ Broadcaster pub/sub<br/>- Multi-consumer support]
        W2A[FFT Processor<br/>- Spectrum computation<br/>- Waterfall generation<br/>- Real-time FFT analysis]
        W2B[Demodulators<br/>- FM/SSB/AM modes<br/>- Normal & Internal modes<br/>- Frequency translation<br/>- Audio processing<br/>- Multi-VFO support]
        W2C[IQ Recorder<br/>- SigMF format recording<br/>- Metadata capture<br/>- Satellite info tagging<br/>- Waterfall snapshot saving]
        W2D[Decoders<br/>- SSTV image decoder ✓<br/>- AFSK packet decoder WIP<br/>- LoRa/GMSK decoders WIP<br/>- Audio Broadcaster for monitoring]
        W3[SDR Local Probe<br/>- Device discovery<br/>- Local SoapySDR enumeration<br/>- Hardware capability detection]
        W4[SDR Remote Probe<br/>- Remote SoapySDR discovery<br/>- Network device scanning<br/>- Remote capability detection]
    end

    %% Hardware Layer
    subgraph Hardware["Hardware Interfaces"]
        direction LR
        H1[Antenna Rotators<br/>- Hamlib compatible<br/>- Az/El control]
        H2[Radios/Rigs<br/>- CAT control<br/>- Frequency tuning]
        H3[Local SDR Devices<br/>- RTL-SDR<br/>- SoapySDR devices<br/>- UHD/USRP]
        H4[Remote SDR Devices<br/>- SoapyRemote<br/>- rtl_tcp servers<br/>- Network receivers]
        H5[SigMF Playback<br/>- Virtual SDR device<br/>- Recording playback<br/>- SigMF metadata reader]
    end

    %% Storage Layer
    subgraph Storage["Data Storage"]
        S1[SigMF Recordings<br/>- .sigmf-data files<br/>- .sigmf-meta files<br/>- Waterfall snapshots]
        S2[Decoded Outputs<br/>- SSTV images<br/>- Packet data]
    end

    %% External Services
    subgraph External["External Data Sources"]
        E1[TLE Data Sources<br/>- CelesTrak<br/>- SatNOGS DB]
        E2[Satellite Databases<br/>- Transmitter info<br/>- Orbital data]
    end

    %% Connections - Frontend to Backend
    A <---|Socket.IO<br/>Bidirectional| B

    %% Backend to Workers
    B ---|Message Queues<br/>Commands & Status| W1
    B ---|Message Queues<br/>Stream Control| W2
    B ---|Message Queues<br/>Discovery Requests| W3
    B ---|Message Queues<br/>Remote Scanning| W4

    %% SDR IQ Distribution via IQ Broadcaster
    W2 ---|IQ Broadcaster<br/>Subscribe| W2A
    W2 ---|IQ Broadcaster<br/>Subscribe| W2B
    W2 ---|IQ Broadcaster<br/>Subscribe| W2C
    W2 ---|IQ Broadcaster<br/>Subscribe Raw IQ| W2D

    %% Demodulator to Decoder Chain
    W2B ---|Internal Mode<br/>Audio Broadcaster| W2D

    %% Data back to Backend
    W2A ---|FFT Data<br/>Spectrum/Waterfall| B
    W2B ---|Audio Data<br/>Demodulated| B
    W2D ---|Decoded Data<br/>Images/Text/Packets| B
    W2D ---|UI Audio Stream<br/>Live Monitoring| B

    %% Recording Storage
    W2C ---|Write SigMF<br/>Recording Files| S1
    W2D ---|Write Decoded<br/>Output Files| S2

    %% Hardware Control
    W1 ---|Control Commands| H1
    W1 ---|Frequency Control| H2
    W2 ---|IQ Data Streaming| H3
    W2 ---|Network Streaming| H4
    W2 ---|Playback Source| H5
    W3 ---|Device Enumeration| H3
    W4 ---|Remote Discovery| H4

    %% Storage Access
    H5 ---|Read Files| S1
    B ---|File Management| S1
    B ---|File Management| S2

    %% External Data
    B ---|HTTP/API Requests| E1
    B ---|Database Queries| E2

    %% Dark Mode Styling
    classDef frontend fill:#1a237e,stroke:#3f51b5,stroke-width:2px,color:#ffffff
    classDef backend fill:#2e7d32,stroke:#4caf50,stroke-width:2px,color:#ffffff
    classDef worker fill:#e65100,stroke:#ff9800,stroke-width:2px,color:#ffffff
    classDef hardware fill:#4a148c,stroke:#9c27b0,stroke-width:2px,color:#ffffff
    classDef storage fill:#01579b,stroke:#0288d1,stroke-width:2px,color:#ffffff
    classDef external fill:#b71c1c,stroke:#f44336,stroke-width:2px,color:#ffffff

    class A frontend
    class B backend
    class W1,W2,W2A,W2B,W2C,W2D,W3,W4 worker
    class H1,H2,H3,H4,H5 hardware
    class S1,S2 storage
    class E1,E2 external

    %% Dashed borders for subgraphs
    style Workers stroke-dasharray: 5 5
    style Hardware stroke-dasharray: 5 5
    style Storage stroke-dasharray: 5 5
    style External stroke-dasharray: 5 5
```

### Signal Processing Data Flow

This diagram shows how radio signals flow through the system from SDR hardware to decoders and UI:

```mermaid
flowchart TB
    %% SDR Source
    SDR[SDR Hardware<br/>RTL-SDR, SoapySDR, UHD]

    %% IQ Broadcaster
    IQB[IQ Broadcaster<br/>Pub/Sub Pattern<br/>Deep copy for each subscriber]

    %% Primary Consumers
    subgraph Consumers["IQ Consumers"]
        FFT[FFT Processor<br/>→ Spectrum Display]
        REC[IQ Recorder<br/>→ SigMF Files]
        DEMOD[Demodulator<br/>FM/SSB/AM]
        IQDEC[IQ Decoders<br/>GMSK/FSK/BPSK]
    end

    %% Demodulator Branches
    subgraph DemodBranch["Demodulator Types"]
        direction TB
        NORM[Normal Mode<br/>User Playback]
        INT[Internal Mode<br/>For Decoders]
    end

    %% Audio Broadcaster for Internal Demodulators
    AUDIOB[Audio Broadcaster<br/>Pub/Sub Pattern<br/>Deep copy for each subscriber]

    %% Decoder Chain
    subgraph DecoderChain["Audio-based Decoder Processing"]
        direction TB
        DEC[Decoder<br/>AFSK]
        UIAUDIO[UI Audio Stream<br/>Live Monitoring]
    end

    %% Output Destinations
    subgraph Outputs["Outputs"]
        SPECUI[Spectrum/Waterfall UI]
        SIGFILE[SigMF Recording Files]
        PLAYBACK[Audio Playback to User]
        DECOUT[Decoded Data<br/>Images/Text/Packets]
        AUDIOUI[UI Audio Player<br/>Decoder Monitoring]
    end

    %% Connections
    SDR -->|Raw IQ Samples| IQB
    SDR -->|Raw IQ Samples| FFT
    IQB -->|Subscribe| REC
    IQB -->|Subscribe| DEMOD
    IQB -->|Subscribe| IQDEC

    DEMOD -->|Branch| NORM
    DEMOD -->|Branch| INT

    NORM -->|Audio Queue| PLAYBACK
    INT -->|Audio Queue| AUDIOB

    AUDIOB -->|Subscribe: decoder| DEC
    AUDIOB -->|Subscribe: ui| UIAUDIO

    FFT -->|FFT Data| SPECUI
    REC -->|Write| SIGFILE
    DEC -->|Decoded Output| DECOUT
    IQDEC -->|Decoded Output| DECOUT
    UIAUDIO -->|Audio Chunks| AUDIOUI

    %% Styling
    classDef hardware fill:#4a148c,stroke:#9c27b0,stroke-width:2px,color:#ffffff
    classDef broadcaster fill:#d84315,stroke:#ff5722,stroke-width:3px,color:#ffffff
    classDef processor fill:#e65100,stroke:#ff9800,stroke-width:2px,color:#ffffff
    classDef output fill:#01579b,stroke:#0288d1,stroke-width:2px,color:#ffffff
    classDef decoder fill:#1b5e20,stroke:#4caf50,stroke-width:2px,color:#ffffff

    class SDR hardware
    class IQB,AUDIOB broadcaster
    class FFT,REC,DEMOD,NORM,INT processor
    class SPECUI,SIGFILE,PLAYBACK,DECOUT,AUDIOUI output
    class DEC,UIAUDIO decoder
```

#### Key Concepts

**IQ Broadcaster (Pub/Sub Pattern):**
- SDR produces raw IQ samples at high rate
- IQBroadcaster distributes to multiple consumers simultaneously
- Each subscriber gets independent queue with deep-copied samples
- Slow consumers: messages dropped rather than blocking producer
- Supports: FFT processor, demodulators, IQ recorder, decoders (LoRa/GMSK)

**Audio Broadcaster (Decoder Pattern):**
- Only used for internal demodulators feeding decoders
- Distributes demodulated audio to:
  - **Decoder subscriber:** SSTV/AFSK decoder processing
  - **UI subscriber:** Live audio monitoring in browser
- Statistics tracking: delivered/dropped message counts per subscriber
- Graceful slow consumer handling

**Chain Processing Example (SSTV):**
1. SDR → IQBroadcaster → Internal FM Demodulator (SSTV)
2. FM Demodulator → AudioBroadcaster input queue
3. AudioBroadcaster → Decoder subscriber → SSTV Decoder → Image output
4. AudioBroadcaster → UI subscriber → Browser audio player

**Why Broadcasters?**
- **Decoupling:** Producers don't know about consumers
- **Scalability:** Add consumers without modifying producers
- **Monitoring:** Per-subscriber statistics and health monitoring
- **Reliability:** Slow consumers don't block fast producers

*   **Frontend:** The frontend is a single-page application built with React, Redux Toolkit, and Material-UI. It communicates with the backend using a socket.io connection for real-time updates, including decoded data display and live audio monitoring.
*   **Backend:** The backend is a Python application built with FastAPI. It provides a REST API and a socket.io interface for the frontend. It manages worker processes, decoder lifecycle, and coordinates the pub/sub architecture for signal distribution.
*   **Workers:** The worker processes are responsible for the heavy lifting. They perform tasks such as satellite tracking, SDR streaming, signal demodulation, data decoding (SSTV implemented, AFSK/LoRa in development), and antenna control. Workers use IQ Broadcaster and Audio Broadcaster for efficient multi-consumer signal distribution.

## Third-Party Libraries & Technologies

### Backend

*   **[FastAPI](https://fastapi.tiangolo.com/):** A modern, fast (high-performance), web framework for building APIs with Python 3.7+ based on standard Python type hints.
*   **[SQLAlchemy](https://www.sqlalchemy.org/):** The Python SQL Toolkit and Object Relational Mapper that gives application developers the full power and flexibility of SQL.
*   **[Skyfield](https://rhodesmill.org/skyfield/):** A modern astronomy library for Python that computes positions for the stars, planets, and satellites in orbit around the Earth.
*   **[NASA/JPL Horizons API](https://ssd-api.jpl.nasa.gov/doc/horizons.html):** Ephemeris vectors and observer geometry for solar-system body tracking.
*   **[SGP4](https://pypi.org/project/sgp4/):** A Python implementation of the SGP4 satellite propagation model.
*   **[Socket.IO](https://python-socketio.readthedocs.io/en/latest/):** A library for real-time, bidirectional, event-based communication.
*   **[pyrtlsdr](https://pypi.org/project/pyrtlsdr/):** A Python wrapper for the RTL-SDR library.
*   **[SoapySDR](https://pypi.org/project/SoapySDR/):** A vendor and platform neutral SDR support library.
*   **[SatDump](https://github.com/SatDump/SatDump):** Satellite decoder suite used for weather image decoding workflows.
*   **[RS (rs1729)](https://github.com/rs1729/RS):** Radiosonde detection and telemetry decoding for RS41, DFM and M10/M20 from VFO-centered IQ, with automatic decoder selection.
*   **[gr-satellites](https://github.com/daniestevez/gr-satellites):** GNU Radio out-of-tree modules for satellite communications decoding.
*   **[GNSS-SDR](https://github.com/gnss-sdr/gnss-sdr):** Open-source software-defined GNSS receiver used by the GNSS decoder path.

### Frontend

*   **[React](https://reactjs.org/):** A JavaScript library for building user interfaces.
*   **[Redux Toolkit](https://redux-toolkit.js.org/):** The official, opinionated, batteries-included toolset for efficient Redux development.
*   **[Material-UI](https://mui.com/):** A popular React UI framework with a comprehensive suite of UI tools.
*   **[Vite](https://vitejs.dev/):** A build tool that aims to provide a faster and leaner development experience for modern web projects.
*   **[Socket.IO Client](https://socket.io/docs/v4/client-api/):** The client-side library for Socket.IO.
*   **[Leaflet](https://leafletjs.com/):** An open-source JavaScript library for mobile-friendly interactive maps.
*   **[MapLibre Maps](https://maplibre.org/):** Open-source map rendering engine used for 2D and globe map views.
*   **[satellite.js](https://github.com/shashwatak/satellite-js):** A JavaScript library to propagate satellite orbits.

## SDR Device Support

Dedicated worker processes provide IQ acquisition, FFT processing, and demodulation support for multiple receiver families:

*   **RTL-SDR** (USB or `rtl_tcp`) workers
*   **Airspy / Airspy HF+** native worker support (**Airspy HF+ currently untested**)
*   **SoapySDR** devices locally or through SoapyRemote: RTL-SDR, Airspy, HackRF, HydraSDR, LimeSDR, MiriSDR, PlutoSDR, UHD/USRP, and SDRplay (RSP series)
*   **UHD/USRP** radios via a UHD worker
*   **Need another SoapySDR device?** Open a GitHub issue and request support.

The SDR architecture uses a pub/sub pattern (IQ Broadcaster) to separate IQ acquisition from signal processing:
*   **IQ Acquisition Workers** stream raw samples to **IQ Broadcaster**
*   **IQ Broadcaster** distributes to multiple subscribers independently:
    *   **FFT Processor** for spectrum/waterfall display
    *   **Demodulators** (FM/SSB/AM) for audio output in normal and internal modes
    *   **IQ Recorder** for SigMF format file capture
*   **Raw IQ Decoders** (BPSK, GMSK) that bypass demodulation
*   **Audio Broadcaster** distributes demodulated audio from internal demodulators to:
*   **Data Decoders** (AFSK) for signal decoding
    *   **UI Audio Stream** for live monitoring in browser

## IQ Recording & Playback

Ground Station includes comprehensive IQ recording and playback capabilities using the [SigMF (Signal Metadata Format)](https://github.com/gnuradio/SigMF) standard:

### Recording Features
*   **SigMF Format:** Records IQ data as `.sigmf-data` files with accompanying `.sigmf-meta` JSON metadata
*   **Automatic Metadata:** Captures center frequency, sample rate, timestamp, and recording duration
*   **Satellite Tracking:** Automatically tags recordings with target satellite name and NORAD ID
*   **Waterfall Snapshots:** Saves PNG snapshots of the waterfall display alongside recordings
*   **Multi-segment Support:** Handles parameter changes (frequency, sample rate) as separate capture segments
*   **Real-time Monitoring:** Live duration counter and visual recording indicator in the UI

### Playback Features
*   **Virtual SDR Device:** Recordings appear as "SigMF Playback" SDR in the device list
*   **Full Processing Pipeline:** Playback supports FFT display, demodulation, and all signal processing
*   **Live-equivalent Decoding:** During playback, demodulators and decoders run exactly as they do with live SDR input
*   **Recording Browser:** Sortable list of recordings with metadata preview (sample rate, duration, timestamp)
*   **Timeline Scrubbing:** A playback position slider above the waterfall status bar shows elapsed/total time and supports seeking to a target time
*   **Seamless Integration:** Switch between live SDR and playback without changing workflows

## Automated Observations

Ground Station includes an automated observation system for scheduled satellite passes:

*   **Monitored Satellites:** Define satellite monitoring templates with hardware configurations, signal parameters, and task definitions.
*   **Automated Pass Scheduling:** Automatically calculate and schedule upcoming passes based on configurable criteria (minimum elevation, lookahead window).
*   **Flexible Task Composition:** Combine IQ recording (SigMF), audio recording, protocol decoding, and AI transcription in a single observation.
*   **Hardware Orchestration:** Control SDR devices, antenna rotators (with satellite tracking), and rigs (with Doppler correction) during scheduled runs.
*   **Live Observation Capability:** Watch the spectrum waterfall, listen to demodulated audio, and view live decoder output during automated passes.
*   **Multi-SDR Observing:** Run automated observations on one SDR while additional SDRs record, decode, and listen to the same pass in parallel.
*   **Status Management:** Track observation status (scheduled, running, completed, failed, cancelled, missed) with automatic cleanup of old entries.
*   **Session Management:** Automated observations run in isolated internal VFO sessions (namespace: "internal:<observation_id>").

## Security

Ground Station is intended for hobby use on a trusted private network with trusted
administrators. Before reporting a vulnerability, read the project's [security policy](SECURITY.md)
for its supported versions, trust boundaries, and reporting process.

## Contributing

We welcome contributions! Please see the [CONTRIBUTING.md](CONTRIBUTING.md) file for details on how to get started.

## Sponsorship

Sponsorship through [GitHub Sponsors](https://github.com/sponsors/sgoudelis) is voluntary support for the continued
development and maintenance of Ground Station. It does not purchase development time, technical support, consulting,
feature priority, influence over the project roadmap, or any promise of future work. Contributions and requests are
considered through the project's normal process.

## Acknowledgments

Ground Station builds on the work of open-source maintainers and data providers. Thank you to:

- **[CelesTrak](https://celestrak.org/)** for orbital element feeds,
  **[SatNOGS](https://db.satnogs.org/api/)** for satellite and transmitter metadata, and
  **[NASA/JPL Horizons](https://ssd-api.jpl.nasa.gov/doc/horizons.html)** for solar-system ephemerides.
- **[Skyfield](https://rhodesmill.org/skyfield/)**,
  **[SGP4](https://pypi.org/project/sgp4/)**, and
  **[satellite.js](https://github.com/shashwatak/satellite-js)** for orbital propagation and celestial position calculations.
- **[RTL-SDR](https://osmocom.org/projects/rtl-sdr/wiki)**,
  **[pyrtlsdr](https://pypi.org/project/pyrtlsdr/)**,
  **[SoapySDR](https://github.com/pothosware/SoapySDR)**,
  **[SoapyRemote](https://github.com/pothosware/SoapyRemote)**, and
  **[UHD](https://github.com/EttusResearch/uhd)** for local and remote receiver access.
- **[SatDump](https://github.com/SatDump/SatDump)**,
  **[RS by rs1729](https://github.com/rs1729/RS)**,
  **[gr-satellites by Daniel Estévez](https://github.com/daniestevez/gr-satellites)**, and
  **[GNSS-SDR](https://github.com/gnss-sdr/gnss-sdr)** for satellite, radiosonde, and navigation signal decoding.
- **[SigMF](https://github.com/gnuradio/SigMF)** for the recording metadata standard used for IQ capture and playback.
- **[Deepgram](https://developers.deepgram.com/)**,
  **[Google Gemini Live](https://ai.google.dev/gemini-api/docs/live)**,
  **[Parakeet.cpp](https://github.com/mudler/parakeet.cpp)**, and
  **[Google Cloud Translation](https://cloud.google.com/translate/docs/reference/rest)** for transcription and translation integrations.
- **[ARISS](https://www.ariss.org/)** (including its
  **[international announcements](https://mastodon.hams.social/@ARISS_Intl)**),
  **[AMSAT](https://www.amsat.org/)**, **[AMSAT-UK](https://amsat-uk.org/)**,
  **[AMSAT-DL](https://amsat-dl.org/)**, **[AMSAT-F](https://site.amsat-f.org/)**,
  **[JAMSAT](https://www.jamsat.or.jp/)**, and **[R4UAB](https://r4uab.ru/)** for calendar announcement feeds;
  **[NOAA SWPC](https://www.swpc.noaa.gov/)** for space weather information; and
  **[The Space Devs / Launch Library 2](https://thespacedevs.com/llapi)** for launch data.

Thanks also to the maintainers of the frameworks and mapping tools listed under
[Third-Party Libraries & Technologies](#third-party-libraries--technologies).

Contains information from the [Mictronics Aircraft Database](https://github.com/Mictronics/aircraft-database),
which is made available under the [ODC Attribution License](https://opendatacommons.org/licenses/by/1-0/).
The bundled snapshot is version **529**, dated **2026-11-01**. Its license and notices
are included with the installed database; the database remains under ODC-By separately
from Ground Station's application code.

Aircraft map silhouettes and ICAO model mappings are adapted from
[tar1090](https://github.com/wiedehopf/tar1090) (GPL-2.0-or-later). The C130
silhouette is by **Peter Lowden**, licensed under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Supplementary icons
are from [Tabler](https://github.com/tabler/tabler-icons) (MIT, **Paweł Kuna**).
The [artwork notices](frontend/public/aircraft-icon-preview/NOTICE.md) include
all upstream credits, pinned sources, adaptation details and bundled licenses.

## License

This project is licensed under the GNU GPL v3. See the [LICENSE](LICENSE) file for details.



![](https://hit.yhype.me/github/profile?account_id=4840328)
![Visitors](https://api.visitorbadge.io/api/visitors?path=https%3A%2F%2Fgithub.com%2Fsgoudelis%2Fground-station&countColor=%23263759)
