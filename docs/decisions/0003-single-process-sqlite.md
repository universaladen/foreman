# 0003: One process, SQLite storage

Status: accepted, 2026-12-01

## Decision

The engine runs on its own asyncio thread inside the application and exposes commands and events. State is stored in SQLite (WAL mode, plain SQL, numbered migrations, one writer).

## Consequences

Simple to install and debug. Quitting the application stops runs; minimising to the tray keeps them. The command and event interface allows a later split into a service. No ORM.
