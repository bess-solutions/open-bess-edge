# Benchmarks — Open BESS Edge v3

> **Estado actual:** Los benchmarks reproducibles de la arquitectura **v3** (`open_bess_edge`) en hardware de borde objetivo están **pendientes de la Fase 2.1** (perfilado de latencia por etapa, p50/p99/p99.9/máximo durante 24 h con `tc netem` y pruebas de *soak* de 1 h / 72 h).

En el núcleo v3 actual únicamente se ejecutan pruebas de latencia determinista sobre loopback TCP dentro de la suite automatizada (`tests/test_latency_realtime.py`), sin afirmar cifras de latencia en hardware físico ni en campo.

## Archivo histórico (arquitectura v2)

Los documentos previos de `docs/benchmarks/` correspondían a la arquitectura v2 (`main.py`, `src/core/`, `ONNXArbitrageAgent`) y se conservan archivados únicamente como referencia histórica (no aplican a v3 ni son reproducibles sobre el código actual):

- [BENCHMARK-001 Latency (v2)](../archive/benchmarks-v2/BENCHMARK-001-latency.md)
- [BENCHMARK-002 Scale (v2)](../archive/benchmarks-v2/BENCHMARK-002-scale.md)
- [BENCHMARK-003 Security (v2)](../archive/benchmarks-v2/BENCHMARK-003-security.md)
- [BENCHMARK-005 Edge Devices (v2)](../archive/benchmarks-v2/BENCHMARK-005-edge-devices.md)
