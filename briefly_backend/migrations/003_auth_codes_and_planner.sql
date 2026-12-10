-- 003: email codes (password reset + two-step), "keep me signed in", planner difficulty, stale RAG chunks.

CREATE TABLE IF NOT EXISTS auth_codes (
    id              UUID PRIMARY KEY,
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    purpose         TEXT NOT NULL CHECK (purpose IN ('login', 'reset', 'enable_2fa')),
    code_hash       TEXT NOT NULL,
    challenge_hash  TEXT NOT NULL,
    attempts        INT NOT NULL DEFAULT 0,
    expires_at      TIMESTAMPTZ NOT NULL,
    used_at         TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_auth_codes_user_purpose ON auth_codes(user_id, purpose, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_auth_codes_challenge ON auth_codes(challenge_hash);

-- Passwords are now required; existing passwordless accounts set one with "Forgot password?".
-- "Lock after 10 minutes idle" conflicted with "Keep me signed in for", so it now defaults to off
-- (students can still switch it on in Settings).
UPDATE users SET settings = settings || '{"lock": false}'::jsonb;
UPDATE users SET settings = settings || '{"session_hours": 24}'::jsonb WHERE NOT (settings ? 'session_hours');
-- two_step used to be a cosmetic toggle; it now really emails a code, so require re-enabling it (verified).
UPDATE users SET settings = settings || '{"two_step": false}'::jsonb;
ALTER TABLE users ALTER COLUMN settings SET DEFAULT
    '{"two_step":false,"require_password":true,"lock":false,"remind":true,"plan":true,"ann":true,"review":true,"dark":false,"session_hours":24}'::jsonb;

-- Planner difficulty: Easy / Medium / Hard (old Small / Big values stay valid and are read as Easy / Hard).
ALTER TABLE assignments DROP CONSTRAINT IF EXISTS assignments_size_check;
ALTER TABLE assignments ADD CONSTRAINT assignments_size_check
    CHECK (size IN ('Easy', 'Medium', 'Hard', 'Small', 'Big'));

-- Chunks of replaced briefs/rubrics/drafts were still searchable and could mix old and new versions in answers.
DELETE FROM document_chunks c USING documents d WHERE c.document_id = d.id AND d.is_active = FALSE;
