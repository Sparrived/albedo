package llm

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"
)

// SyncResult reports the outcome of create-only AMKR task registration.
type SyncResult struct {
	Created  []string
	Existing []string
	Failed   map[string]string
}

// SyncAMKRTasks ensures every task in taskNames exists in the given AMKR workspace.
// Existing tasks are never overwritten so model bindings and sampling params managed
// in the AMKR UI are strictly preserved.
func SyncAMKRTasks(ctx context.Context, baseURL, adminAPIKey, workspace string, taskNames []string) (*SyncResult, error) {
	baseURL = strings.TrimRight(strings.TrimSpace(baseURL), "/")
	adminAPIKey = strings.TrimSpace(adminAPIKey)
	workspace = strings.TrimSpace(workspace)
	if baseURL == "" || adminAPIKey == "" {
		return nil, fmt.Errorf("amkr sync requires base_url and admin_api_key")
	}

	cli := &http.Client{Timeout: 15 * time.Second, Transport: newPreferIPv4Transport()}
	existing, rev, err := listAMKRTasks(ctx, cli, baseURL, adminAPIKey, workspace)
	if err != nil {
		return nil, err
	}

	res := &SyncResult{Failed: make(map[string]string)}
	seen := make(map[string]bool)
	for _, raw := range taskNames {
		name := strings.TrimSpace(raw)
		if name == "" || seen[name] {
			continue
		}
		seen[name] = true
		if existing[name] {
			res.Existing = append(res.Existing, name)
			continue
		}
		newRev, cerr := createAMKRTask(ctx, cli, baseURL, adminAPIKey, workspace, name, rev)
		if cerr != nil && isStaleRevisionErr(cerr) {
			_, freshRev, lerr := listAMKRTasks(ctx, cli, baseURL, adminAPIKey, workspace)
			if lerr == nil {
				rev = freshRev
				newRev, cerr = createAMKRTask(ctx, cli, baseURL, adminAPIKey, workspace, name, rev)
			}
		}
		if cerr != nil {
			res.Failed[name] = cerr.Error()
			continue
		}
		if newRev != "" {
			rev = newRev
		}
		existing[name] = true
		res.Created = append(res.Created, name)
	}
	return res, nil
}

func listAMKRTasks(ctx context.Context, cli *http.Client, baseURL, apiKey, workspace string) (map[string]bool, string, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, baseURL+"/api/tasks", nil)
	if err != nil {
		return nil, "", err
	}
	req.Header.Set("Authorization", "Bearer "+apiKey)
	if workspace != "" {
		req.Header.Set("X-AMKR-Workspace", workspace)
	}
	resp, err := cli.Do(req)
	if err != nil {
		return nil, "", fmt.Errorf("amkr list tasks: %w", err)
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(io.LimitReader(resp.Body, 512*1024))
	if resp.StatusCode != http.StatusOK {
		return nil, "", fmt.Errorf("amkr GET /api/tasks HTTP %d: %s", resp.StatusCode, extractAMKRError(raw))
	}
	var doc struct {
		Tasks []struct {
			Name string `json:"name"`
		} `json:"tasks"`
		ConfigRevision string `json:"config_revision"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		return nil, "", fmt.Errorf("amkr parse tasks: %w", err)
	}
	present := make(map[string]bool, len(doc.Tasks))
	for _, t := range doc.Tasks {
		if n := strings.TrimSpace(t.Name); n != "" {
			present[n] = true
		}
	}
	return present, doc.ConfigRevision, nil
}

func createAMKRTask(ctx context.Context, cli *http.Client, baseURL, apiKey, workspace, name, revision string) (string, error) {
	body, _ := json.Marshal(map[string]any{
		"name":            name,
		"config_revision": revision,
	})
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, baseURL+"/api/tasks", bytes.NewReader(body))
	if err != nil {
		return "", err
	}
	req.Header.Set("Authorization", "Bearer "+apiKey)
	req.Header.Set("Content-Type", "application/json")
	if workspace != "" {
		req.Header.Set("X-AMKR-Workspace", workspace)
	}
	resp, err := cli.Do(req)
	if err != nil {
		return "", fmt.Errorf("amkr create task %q: %w", name, err)
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(io.LimitReader(resp.Body, 64*1024))
	if resp.StatusCode != http.StatusOK && resp.StatusCode != http.StatusCreated {
		return "", fmt.Errorf("HTTP %d: %s", resp.StatusCode, extractAMKRError(raw))
	}
	var doc struct {
		ConfigRevision string `json:"config_revision"`
	}
	_ = json.Unmarshal(raw, &doc)
	return doc.ConfigRevision, nil
}

func extractAMKRError(raw []byte) string {
	var m map[string]any
	if err := json.Unmarshal(raw, &m); err == nil {
		for _, k := range []string{"error", "message", "detail"} {
			if s, ok := m[k].(string); ok && strings.TrimSpace(s) != "" {
				return strings.TrimSpace(s)
			}
		}
	}
	s := strings.TrimSpace(string(raw))
	if len(s) > 200 {
		s = s[:200]
	}
	return s
}

func isStaleRevisionErr(err error) bool {
	if err == nil {
		return false
	}
	msg := err.Error()
	return strings.Contains(msg, "409") || strings.Contains(msg, "配置版本已变更")
}
