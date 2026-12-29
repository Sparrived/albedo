package meme

import (
	"log/slog"
	"time"
)

// dualMemeBackend mirrors jargon, cursor, and inference log writes across SQLite and PostgreSQL
// while keeping IDs and state synchronized from primary -> secondary.
type dualMemeBackend struct {
	primary       syncCapableMemeBackend
	secondary     syncCapableMemeBackend
	secondaryName string
	logger        *slog.Logger
}

func newDualMemeBackend(sq *sqliteMemeBackend, pg *pgMemeBackend, readPG bool, logger *slog.Logger) *dualMemeBackend {
	if logger == nil {
		logger = slog.Default()
	}
	if readPG {
		return &dualMemeBackend{
			primary:       pg,
			secondary:     sq,
			secondaryName: "sqlite",
			logger:        logger,
		}
	}
	return &dualMemeBackend{
		primary:       sq,
		secondary:     pg,
		secondaryName: "postgres",
		logger:        logger,
	}
}

func (d *dualMemeBackend) warnSecondary(op string, err error) {
	if err != nil {
		d.logger.Warn("dual meme store secondary write failed", "secondary", d.secondaryName, "op", op, "err", err)
	}
}

func (d *dualMemeBackend) loadAllJargons() ([]Jargon, error) {
	return d.primary.loadAllJargons()
}

func (d *dualMemeBackend) getCursor(channel, learner string) (int64, time.Time, error) {
	return d.primary.getCursor(channel, learner)
}

func (d *dualMemeBackend) setCursor(channel, learner string, lastSeq int64, runAt time.Time) error {
	if err := d.primary.setCursor(channel, learner, lastSeq, runAt); err != nil {
		return err
	}
	d.warnSecondary("setCursor", d.secondary.setCursor(channel, learner, lastSeq, runAt))
	return nil
}

func (d *dualMemeBackend) recordJargonSighting(term string, evidenceSeq int64, now time.Time) (Jargon, error) {
	j, err := d.primary.recordJargonSighting(term, evidenceSeq, now)
	if err != nil {
		return Jargon{}, err
	}
	d.warnSecondary("recordJargonSighting", d.secondary.syncJargon(j))
	return j, nil
}

func (d *dualMemeBackend) updateJargonInference(id int64, status, meaning, vibe string, inferredCount int, now time.Time) error {
	if err := d.primary.updateJargonInference(id, status, meaning, vibe, inferredCount, now); err != nil {
		return err
	}
	if j, err := d.primary.getJargonByID(id); err == nil {
		d.warnSecondary("updateJargonInference", d.secondary.syncJargon(j))
	} else {
		d.warnSecondary("updateJargonInference", d.secondary.updateJargonInference(id, status, meaning, vibe, inferredCount, now))
	}
	return nil
}

func (d *dualMemeBackend) pinJargon(term, meaning, vibe, matchMode string, now time.Time) (Jargon, error) {
	j, err := d.primary.pinJargon(term, meaning, vibe, matchMode, now)
	if err != nil {
		return Jargon{}, err
	}
	d.warnSecondary("pinJargon", d.secondary.syncJargon(j))
	return j, nil
}

func (d *dualMemeBackend) getJargonByNorm(norm string) (Jargon, error) {
	return d.primary.getJargonByNorm(norm)
}

func (d *dualMemeBackend) getJargonByID(id int64) (Jargon, error) {
	return d.primary.getJargonByID(id)
}

func (d *dualMemeBackend) setJargonStatus(id int64, status string) (bool, error) {
	ok, err := d.primary.setJargonStatus(id, status)
	if err != nil {
		return false, err
	}
	if ok {
		if j, jerr := d.primary.getJargonByID(id); jerr == nil {
			d.warnSecondary("setJargonStatus", d.secondary.syncJargon(j))
		} else {
			_, serr := d.secondary.setJargonStatus(id, status)
			d.warnSecondary("setJargonStatus", serr)
		}
	}
	return ok, nil
}

func (d *dualMemeBackend) disableByQuery(query string) (int, error) {
	n, err := d.primary.disableByQuery(query)
	if err != nil {
		return 0, err
	}
	if n > 0 {
		_, serr := d.secondary.disableByQuery(query)
		d.warnSecondary("disableByQuery", serr)
	}
	return n, nil
}

func (d *dualMemeBackend) listJargons(status, query string, limit int) ([]Jargon, error) {
	return d.primary.listJargons(status, query, limit)
}

func (d *dualMemeBackend) appendInferenceLog(entry InferenceLog) error {
	if err := d.primary.appendInferenceLog(entry); err != nil {
		return err
	}
	d.warnSecondary("appendInferenceLog", d.secondary.appendInferenceLog(entry))
	return nil
}

func (d *dualMemeBackend) getInferenceLogs(jargonID int64, limit int) ([]InferenceLog, error) {
	return d.primary.getInferenceLogs(jargonID, limit)
}

func (d *dualMemeBackend) pruneStaleCandidates(olderThan time.Time, maxSeen int) (int64, error) {
	n, err := d.primary.pruneStaleCandidates(olderThan, maxSeen)
	if err != nil {
		return 0, err
	}
	if n > 0 {
		_, serr := d.secondary.pruneStaleCandidates(olderThan, maxSeen)
		d.warnSecondary("pruneStaleCandidates", serr)
	}
	return n, nil
}

func (d *dualMemeBackend) stats() (Stats, error) {
	return d.primary.stats()
}
