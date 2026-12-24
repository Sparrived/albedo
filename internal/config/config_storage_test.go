package config

import (
	"os"
	"path/filepath"
	"testing"
)

func TestStorageConfigDefaultsAndValidation(t *testing.T) {
	dir := t.TempDir()

	writeCfg := func(name, body string) string {
		p := filepath.Join(dir, name)
		if err := os.WriteFile(p, []byte(body), 0o644); err != nil {
			t.Fatalf("write %s: %v", name, err)
		}
		return p
	}

	// Default config stays sqlite without requiring DSN.
	cfg, err := Load(writeCfg("default.yaml", `
name: "月白"
llm:
  base_url: "http://127.0.0.1:8000"
`))
	if err != nil {
		t.Fatalf("Load default: %v", err)
	}
	if cfg.Storage.Backend != "sqlite" || cfg.Storage.ReadBackend != "sqlite" {
		t.Fatalf("expected sqlite/sqlite defaults, got %+v", cfg.Storage)
	}
	if cfg.Storage.Postgres.MaxConns != 6 || cfg.Storage.Postgres.QueryTimeoutSec != 5 {
		t.Fatalf("unexpected postgres pool defaults: %+v", cfg.Storage.Postgres)
	}

	// Dual mode with env-expanded DSN.
	t.Setenv("TEST_ALBEDO_PG_DSN", "postgresql://albedo_app:pw@127.0.0.1:5432/albedo")
	cfg, err = Load(writeCfg("dual.yaml", `
name: "月白"
llm:
  base_url: "http://127.0.0.1:8000"
storage:
  backend: "dual"
  read_backend: "postgres"
  postgres:
    dsn: "${TEST_ALBEDO_PG_DSN}"
    max_conns: 8
    query_timeout_seconds: 4
`))
	if err != nil {
		t.Fatalf("Load dual: %v", err)
	}
	if cfg.Storage.Backend != "dual" || cfg.Storage.ReadBackend != "postgres" || cfg.Storage.Postgres.MaxConns != 8 {
		t.Fatalf("unexpected dual config: %+v", cfg.Storage)
	}

	// Postgres mode defaults read_backend to postgres.
	cfg, err = Load(writeCfg("pg.yaml", `
name: "月白"
llm:
  base_url: "http://127.0.0.1:8000"
storage:
  backend: "postgres"
  postgres:
    dsn: "${TEST_ALBEDO_PG_DSN}"
`))
	if err != nil {
		t.Fatalf("Load postgres: %v", err)
	}
	if cfg.Storage.ReadBackend != "postgres" {
		t.Fatalf("expected read_backend=postgres, got %q", cfg.Storage.ReadBackend)
	}

	// Invalid cases must fail validation.
	for _, tc := range []struct {
		name string
		yaml string
	}{
		{"missing_dsn_dual", "name: x\nllm:\n  base_url: http://127.0.0.1:8000\nstorage:\n  backend: dual\n"},
		{"missing_dsn_pg", "name: x\nllm:\n  base_url: http://127.0.0.1:8000\nstorage:\n  backend: postgres\n"},
		{"bad_backend", "name: x\nllm:\n  base_url: http://127.0.0.1:8000\nstorage:\n  backend: mysql\n"},
		{"sqlite_read_pg", "name: x\nllm:\n  base_url: http://127.0.0.1:8000\nstorage:\n  backend: sqlite\n  read_backend: postgres\n"},
		{"pg_read_sqlite", "name: x\nllm:\n  base_url: http://127.0.0.1:8000\nstorage:\n  backend: postgres\n  read_backend: sqlite\n  postgres:\n    dsn: postgresql://u:p@127.0.0.1:5432/db\n"},
	} {
		if _, err := Load(writeCfg(tc.name+".yaml", tc.yaml)); err == nil {
			t.Errorf("case %s: expected validation error, got nil", tc.name)
		}
	}
}
