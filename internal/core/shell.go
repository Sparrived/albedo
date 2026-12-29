package core

import (
	"bytes"
	"context"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"time"
)

// RunShellCommand executes a shell command inside homeDir using a non-login bash shell
// (preserving /app/.venv/bin in PATH and setting HOME=homeDir).
func RunShellCommand(ctx context.Context, homeDir, command string) (string, int, error) {
	var cmd *exec.Cmd
	if runtime.GOOS == "windows" {
		cmd = exec.CommandContext(ctx, "cmd", "/C", command)
	} else {
		// Use non-login bash (-c) so Debian/Linux /etc/profile does not overwrite
		// container PATH and strip /app/.venv/bin.
		cmd = exec.CommandContext(ctx, "bash", "-c", command)
	}
	if strings.TrimSpace(homeDir) != "" {
		cmd.Dir = homeDir
	}
	cmd.Env = BuildShellEnv(homeDir)

	var buf bytes.Buffer
	cmd.Stdout = &buf
	cmd.Stderr = &buf
	cmd.WaitDelay = 3 * time.Second
	err := cmd.Run()
	exitCode := 0
	if err != nil {
		if ee, ok := err.(*exec.ExitError); ok {
			exitCode = ee.ExitCode()
		} else {
			exitCode = -1
		}
	}
	return buf.String(), exitCode, err
}

// BuildShellEnv builds the child process environment with HOME set to homeDir
// and /app/.venv/bin prepended to PATH when present.
func BuildShellEnv(homeDir string) []string {
	rawEnv := os.Environ()
	env := make([]string, 0, len(rawEnv)+2)
	pathVal := ""
	for _, kv := range rawEnv {
		if strings.HasPrefix(kv, "HOME=") {
			continue
		}
		if strings.HasPrefix(kv, "PATH=") {
			pathVal = strings.TrimPrefix(kv, "PATH=")
			continue
		}
		env = append(env, kv)
	}
	if runtime.GOOS != "windows" {
		if st, err := os.Stat("/app/.venv/bin"); err == nil && st.IsDir() {
			if !strings.HasPrefix(pathVal, "/app/.venv/bin:") && pathVal != "/app/.venv/bin" {
				if pathVal == "" {
					pathVal = "/app/.venv/bin:/usr/local/bin:/usr/bin:/bin"
				} else {
					pathVal = "/app/.venv/bin:" + pathVal
				}
			}
		}
	}
	if pathVal != "" {
		env = append(env, "PATH="+pathVal)
	}
	if strings.TrimSpace(homeDir) != "" {
		env = append(env, "HOME="+homeDir)
	}
	return env
}
