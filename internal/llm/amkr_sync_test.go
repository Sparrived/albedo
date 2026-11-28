package llm

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
)

func TestSyncAMKRTasksCreateOnlyAndRevisionRetry(t *testing.T) {
	var mu sync.Mutex
	tasks := map[string]bool{"response_generate": true}
	rev := "rev-1"
	firstPost := true

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer panel-secret" {
			http.Error(w, `{"error":"unauthorized"}`, http.StatusUnauthorized)
			return
		}
		if r.Header.Get("X-AMKR-Workspace") != "sirius-pulse/sirius" {
			http.Error(w, `{"error":"wrong workspace"}`, http.StatusBadRequest)
			return
		}
		mu.Lock()
		defer mu.Unlock()
		switch r.Method {
		case http.MethodGet:
			list := make([]map[string]string, 0, len(tasks))
			for n := range tasks {
				list = append(list, map[string]string{"name": n})
			}
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tasks":           list,
				"config_revision": rev,
			})
		case http.MethodPost:
			var req struct {
				Name           string `json:"name"`
				ConfigRevision string `json:"config_revision"`
			}
			_ = json.NewDecoder(r.Body).Decode(&req)
			if firstPost {
				firstPost = false
				rev = "rev-2"
				w.WriteHeader(http.StatusConflict)
				_, _ = w.Write([]byte(`{"error":"配置版本已变更，请刷新重试"}`))
				return
			}
			if req.ConfigRevision != rev {
				w.WriteHeader(http.StatusConflict)
				_, _ = w.Write([]byte(`{"error":"配置版本已变更"}`))
				return
			}
			tasks[req.Name] = true
			rev = rev + "+"
			w.WriteHeader(http.StatusCreated)
			_ = json.NewEncoder(w).Encode(map[string]any{"config_revision": rev})
		}
	}))
	defer srv.Close()

	res, err := SyncAMKRTasks(
		context.Background(),
		srv.URL,
		"panel-secret",
		"sirius-pulse/sirius",
		[]string{"response_generate", "group_glance", "image_caption"},
	)
	if err != nil {
		t.Fatalf("SyncAMKRTasks error: %v", err)
	}
	if len(res.Failed) != 0 {
		t.Fatalf("expected 0 failures, got %+v", res.Failed)
	}
	if len(res.Existing) != 1 || res.Existing[0] != "response_generate" {
		t.Fatalf("unexpected existing: %+v", res.Existing)
	}
	if len(res.Created) != 2 || res.Created[0] != "group_glance" || res.Created[1] != "image_caption" {
		t.Fatalf("unexpected created: %+v", res.Created)
	}
}
