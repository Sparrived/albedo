package memory

import (
	"os"
	"path/filepath"
	"sort"
	"time"
)

type cachedFileEntry struct {
	path    string
	size    int64
	modTime time.Time
}

// PruneDirByAgeAndSize removes stale and oversized regular files from dir (non-recursive).
// Files older than maxAge (if >0) are removed first; then oldest remaining files are removed
// until total bytes <= maxBytes (if >0). Returns number of deleted files and freed bytes.
func PruneDirByAgeAndSize(dir string, maxAge time.Duration, maxBytes int64) (int, int64) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return 0, 0
	}
	var files []cachedFileEntry
	var totalBytes int64
	for _, e := range entries {
		if e.IsDir() {
			continue
		}
		info, ierr := e.Info()
		if ierr != nil || !info.Mode().IsRegular() {
			continue
		}
		files = append(files, cachedFileEntry{
			path:    filepath.Join(dir, e.Name()),
			size:    info.Size(),
			modTime: info.ModTime(),
		})
		totalBytes += info.Size()
	}
	if len(files) == 0 {
		return 0, 0
	}

	sort.Slice(files, func(i, j int) bool {
		return files[i].modTime.Before(files[j].modTime)
	})

	cutoff := time.Time{}
	if maxAge > 0 {
		cutoff = time.Now().Add(-maxAge)
	}

	removed := 0
	var freed int64
	for _, f := range files {
		tooOld := !cutoff.IsZero() && f.modTime.Before(cutoff)
		overQuota := maxBytes > 0 && totalBytes > maxBytes
		if !tooOld && !overQuota {
			break
		}
		if err := os.Remove(f.path); err == nil {
			removed++
			freed += f.size
			totalBytes -= f.size
		}
	}
	return removed, freed
}
