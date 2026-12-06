# Estado del proyecto — Open BESS Edge v3.1.0

<!-- tests:312 -->
Pruebas: 305 canónicas del núcleo de borde BESS (100% passing en cualquier entorno) + 7 opcionales de módulos experimentales (CAN/DBC con cantools, IEC 104 con c104; total 312). Cobertura >=93% global y >=95% por módulo en `safety/`, `control/` y `modbus/` (`scripts/check_coverage.py`). Verificado por `scripts/verify_claims.py`.

| Componente | Madurez | Evidencia |
|---|---|---|
| Códec, perfiles, driver y transporte Modbus | probado con emulador y proxy TCP de fallas | unitarios, propiedades, E2E, `tests/test_transport_faults.py`, matriz pymodbus 3.9.2–última `<4` (CI) |
| Envolvente de seguridad | probada (fail-closed) | unitarios, propiedades, fuzz, máquina de estados Hypothesis |
| FFR/droop, Volt/VAR | probados numéricamente y en lazo cerrado | unitarios, propiedades, E2E |
| Contexto de instalación, medidor y API | probado E2E y en simulación | 55 tests de instalación, BTM peak shaving, BESS-GUARD-091, API token |
| Nodo (fail-safe, auditoría, salud) | probado E2E y con máquina de estados | `tests/test_node.py`, `tests/test_node_statemachine.py`, fuzz, detección de truncado con ancla externa (SHA-256 sin clave) en `audit.py`, latencia loopback |
| Seguridad OT (documentación y contenedor) | análisis STRIDE, brechas IEC 62443-4-2 y contenedor endurecido v3 | `docs/security/THREAT_MODEL_STRIDE.md`, `docs/security/IEC_62443_4_2_MAPPING.md`, `Dockerfile.hardened` (`--read-only --cap-drop=ALL`) |
| CAN/DBC, IEC 104, GOOSE | experimental | ver README |
| Hardware real, NTSyCS, ciberseguridad OT | **pendiente de homologación** | Criterio formal HIL/banco físico: protocolo de 72h continuas con inversor comercial (Huawei SUN2000 / SMA Tripower) cumpliendo FFR <500ms y cero disparos espurios en envolvente |

Estado de empaquetado: Dockerfile v3 mínimo verificado y publicado por el pipeline de CI/CD (GitHub Actions).
Documentación: `README.md`, `SECURITY.md`, `CITATION.cff` y especificaciones en `docs/spec/` alineadas formalmente con v3.1.0.
