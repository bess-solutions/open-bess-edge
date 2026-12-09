# 🔍 BESSAI Compliance & Traceability Matrix (Histórico v2)

> **Nota histórica (arquitectura v2):** La tabla inferior referencia rutas de archivos de la arquitectura v2 previa (`src/core/`, `src/interfaces/`, `src/drivers/`) que ya no existen en **Open BESS Edge v3** (`src/open_bess_edge/`). Para la trazabilidad vigente en v3, consulta [chile-regulatory.md](../chile-regulatory.md) y `docs/security/IEC_62443_4_2_MAPPING.md`.

---

## 🛡️ Control Traceability Matrix (v2 — Archivo Histórico)

| Standard / Control | Description | Code Component (v2) | Automated Verification Test (v2) |
|---|---|---|---|
| **NTSyCS Cap. 4.2** | Power ramp rate limit $\le 10\%/\text{min}$ | `src/core/safety.py` | `tests/test_safety.py` |
| **NTSyCS Cap. 6.1** | Secure mTLS telemetry data channel | `src/interfaces/ot_tls_config.py` | `tests/test_ot_tls.py` |
| **IEC 62443 SL-1** | Basic authentication & input boundaries | `src/interfaces/totp_auth.py` | `tests/test_totp_auth.py` |
| **IEC 62443 SL-2** | Request rate limiting & perimeter defense | `src/interfaces/server.py` | `tests/test_server.py` |
| **BESSAI-SIM-001** | Simulator limits & physical boundary logic | `src/drivers/simulator_driver.py` | `tests/interop/test_driver_contract.py` |
| **Self-Healing Loop** | Autonomous driver reconnection and heal | `src/core/watchdog_manager.py` | `tests/test_watchdog_manager.py` |

---

## 🛠️ Verification Execution

To run the automated compliance verifications locally, invoke:
```bash
.venv/Scripts/pytest
```
