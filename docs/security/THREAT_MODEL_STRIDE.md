# Modelo de Amenazas STRIDE — Open BESS Edge v3

> **Alcance:** Pasarela de borde `open_bess_edge` (Modbus TCP, lazo de control, API HTTP de salud/despacho, registro de auditoría y empaquetado).  
> **Principio:** Separar controles verificados en código/tests de las brechas pendientes para despliegue en subestación.

---

## 1. Superficies de Ataque y Análisis STRIDE

| Categoría STRIDE | Vector / Activo | Amenaza Concreta | Mitigación Implementada | Riesgo Residual / Brecha |
|---|---|---|---|---|
| **Spoofing (Suplantación)** | Canal Modbus TCP hacia PCS / `grid_meter` | Modbus TCP carece de autenticación nativa; un actor en la red OT podría inyectar respuestas falsas o usurpar el `unit_id`. | Validación de `transaction_id` y `unit_id` en `pymodbus>=3.9.2`; rango físico de plausibilidad en `SafetyEnvelope` (`BESS-GUARD-090`/`091`); verificación por relectura (`verify_writes`). | Sin aislamiento L2/L3 (VLAN + firewall allowlist hacia `PCS:502`), un atacante en la misma subred podría suplantar paquetes TCP. Ver reglas de segmentación en [docs/cybersecurity.md](../cybersecurity.md). |
| **Spoofing (Suplantación)** | API HTTP (`/reset`, `/dispatch`, `/status`) | Peticiones no autorizadas de reset de disparo enclavado o cambio de despacho base. | `HealthServer` y `DispatchAPI` exigen token compartido (`X-Reset-Token` / `Authorization: Bearer`) para operaciones mutantes y bloquean el arranque en interfaces no-loopback si falta token. | Solo texto plano (sin TLS/mTLS nativo fuera de loopback) y sin rotación automática ni rate limiting. |
| **Tampering (Manipulación)** | Registro de auditoría (`audit.jsonl`) | Alteración, borrado, reordenamiento o **truncado de cola** para ocultar disparos o consignas indebidas. | Cadena con **digest SHA-256 sin clave** (`seq`, `prev`, `hash`, sin HMAC ni firma asimétrica) verificable vía `AuditLog` / `verify_chain` + **detección de truncado y alteración con ancla externa** mediante `AuditLog.checkpoint()` y `verify-audit --expected-seq/--expected-hash` o `--checkpoint`. | Es *tamper-evident*, **no *tamper-proof***: como el digest SHA-256 es sin clave, un atacante con acceso de escritura sobre `audit.jsonl` puede reescribir o truncar el archivo y recalcular hashes válidos. La detección de truncado y alteración es efectiva **únicamente** cuando el ancla (`checkpoint`) se exporta y mantiene **fuera del alcance del atacante** (syslog remoto/SIEM, almacenamiento WORM o custodia fuera de banda del operador). |
| **Repudiation (Repudio)** | Eventos de operación y contingencias | Negar qué consigna o disparo ocurrió en una contingencia de frecuencia. | Trazabilidad append-only (`NODE_START`, `RULE_SET`, `FAULTS`, `CONTINGENCY`, `WRITE_FAILURE`, `STATE`) con sello temporal y hash SHA-256 encadenado sin clave, verificable contra un ancla externa (`checkpoint`). | Sin firma criptográfica asimétrica ni HMAC (digest SHA-256 sin clave): es *tamper-evident* con ancla externa, pero no *tamper-proof* ni provee no repudio criptográfico por sí solo; depende de custodia del archivo y del ancla fuera del alcance del atacante. |
| **Information Disclosure (Divulgación)** | Telemetría en tránsito y `/status` | Lectura pasiva de SoC, despacho o estado de reglas en red local. | Bind por defecto en `127.0.0.1` (`HealthConfig`, `DispatchConfig`); sin credenciales embebidas en el código fuente (`bandit`). | Tráfico Modbus TCP y HTTP loopback viaja sin cifrar; exposición remota requiere túnel TLS/VPN o proxy mTLS. |
| **Denial of Service (DoS)** | Lazo Modbus / API HTTP | Saturación de red, respuestas truncadas/gota a gota (*slowloris*), o tramas HTTP gigantes. | `PyModbusTransport` acota toda operación con `asyncio.wait_for(..., timeout*1.5+0.1)` y serializa bajo `self._lock`; `EdgeNode` transiciona a `SAFE_STATE` (`0 kW / 0 kvar`) tras `comm_loss_hold_s`; `HealthServer` limita lectura HTTP. | Falta rate limiting explícito en endpoints HTTP y hardening de kernel/firewall en el host anfitrión. |
| **Elevation of Privilege (Elevación)** | Contenedor e imagen de runtime | Escape de contenedor o escritura en binario/configuración en el gateway. | `Dockerfile` y `Dockerfile.hardened` ejecutan bajo usuario sin privilegios (`UID 10001`), compatibles con `--read-only --cap-drop=ALL --security-opt no-new-privileges`; la ejecución `--read-only` requiere montar un volumen escribible en `/var/lib/open-bess-edge` para `/var/lib/open-bess-edge/audit.jsonl` (más `--tmpfs /tmp:rw,noexec,nosuid`). | Pendiente firma de imágenes (`cosign`), SBOM CycloneDX y fijación de hashes en `requirements` (Fase 4.5). |

---

## 2. Evidencia Verificable en el Repositorio

- Inyección de fallas TCP y límites de tiempo deterministas: [tests/test_transport_faults.py](../../tests/test_transport_faults.py)
- Verificación de cadena de auditoría y detección de truncado de cola: [tests/test_audit_health_cli.py](../../tests/test_audit_health_cli.py)
- Seguridad HTTP por token y rechazo de enlaces remotos sin token: [tests/test_dispatch_api.py](../../tests/test_dispatch_api.py), [tests/test_audit_health_cli.py](../../tests/test_audit_health_cli.py)
- Análisis estático de seguridad: `bandit -q -r src/open_bess_edge -x src/open_bess_edge/experimental` y `pip-audit` en CI.
