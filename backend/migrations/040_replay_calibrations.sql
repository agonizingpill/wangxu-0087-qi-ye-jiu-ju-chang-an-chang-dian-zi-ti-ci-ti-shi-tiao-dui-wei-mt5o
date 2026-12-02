-- On-site calibrations pin one cue mark to one observed mark. A replay accepts
-- at most one calibration; the row's identity is the alignment generation.
CREATE TABLE calibrations(
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    replay_code text NOT NULL REFERENCES cue_replays(code),
    reference_index integer NOT NULL CHECK(reference_index >= 0),
    replay_index integer NOT NULL CHECK(replay_index >= 0),
    created_by text NOT NULL REFERENCES users(username),
    created_at timestamptz NOT NULL DEFAULT now(),
    accepted_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX calibrations_one_per_replay ON calibrations(replay_code);

-- Alignment results become versioned per replay: generation 0 is the
-- pre-calibration calculation, generation 1 belongs to the accepted
-- calibration. Once a calibration exists, the generation-0 row stays on record
-- but can never back a signature.
ALTER TABLE accepted_cues DROP CONSTRAINT IF EXISTS accepted_cues_replay_code_fkey;
ALTER TABLE accepted_cues DROP CONSTRAINT IF EXISTS accepted_cues_replay_code_key;

ALTER TABLE alignment_results DROP CONSTRAINT IF EXISTS alignment_results_pkey;
ALTER TABLE alignment_results DROP CONSTRAINT IF EXISTS alignment_results_replay_code_fkey;
ALTER TABLE alignment_results ADD COLUMN id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY;
ALTER TABLE alignment_results ADD COLUMN calibration_id bigint REFERENCES calibrations(id);
ALTER TABLE alignment_results ADD COLUMN scope smallint NOT NULL DEFAULT 0 CHECK(scope IN (0, 1));
ALTER TABLE alignment_results
    ADD CONSTRAINT alignment_results_replay_fkey FOREIGN KEY(replay_code) REFERENCES cue_replays(code);
ALTER TABLE alignment_results
    ADD CONSTRAINT alignment_results_calibration_fkey FOREIGN KEY(calibration_id) REFERENCES calibrations(id);
CREATE UNIQUE INDEX alignment_results_one_per_scope
    ON alignment_results(replay_code, scope);

-- A signature records exactly which calibration (if any) and which alignment
-- result were judged, so the cue sheet can always be reconciled against them.
ALTER TABLE accepted_cues ADD COLUMN calibration_id bigint REFERENCES calibrations(id);
ALTER TABLE accepted_cues ADD COLUMN alignment_id bigint NOT NULL REFERENCES alignment_results(id);
ALTER TABLE accepted_cues ADD CONSTRAINT accepted_cues_generation_check
    CHECK((calibration_id IS NULL AND alignment_id IS NOT NULL)
          OR (calibration_id IS NOT NULL AND alignment_id IS NOT NULL));
