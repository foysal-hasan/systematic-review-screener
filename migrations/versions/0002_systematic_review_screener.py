"""Systematic review screener: reviews, imported records, blind votes, checks and queue orders."""

from alembic import op

revision = "systematic_review_screener_01"
down_revision = "0001"

NAME = "systematic_review_screener"
TABLES = ("reviews", "imports", "records", "votes", "opinions", "checks", "rankings", "queries")


def upgrade() -> None:
    op.execute(f"""
    CREATE TABLE {NAME}_reviews (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        name text NOT NULL,
        question text NOT NULL,
        criteria jsonb NOT NULL,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ON {NAME}_reviews (org_id, id DESC);

    CREATE TABLE {NAME}_imports (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        review_id uuid NOT NULL REFERENCES {NAME}_reviews ON DELETE CASCADE,
        filename text NOT NULL,
        source text NOT NULL,
        content bytea,  -- only until it was read
        status text NOT NULL DEFAULT 'working' CHECK (status IN ('working', 'ready', 'failed')),
        error text,
        records int NOT NULL DEFAULT 0,
        duplicates int NOT NULL DEFAULT 0,
        skipped int NOT NULL DEFAULT 0,
        shortened int NOT NULL DEFAULT 0,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ON {NAME}_imports (org_id, review_id, id DESC);
    CREATE INDEX ON {NAME}_imports (review_id);

    -- A decision is NULL until two votes agree or a third person decides. Until then nobody may learn of a vote.
    CREATE TABLE {NAME}_records (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        review_id uuid NOT NULL REFERENCES {NAME}_reviews ON DELETE CASCADE,
        number int NOT NULL,
        source text NOT NULL,
        title text NOT NULL,
        abstract text NOT NULL,
        authors text NOT NULL,
        year text NOT NULL,
        doi text NOT NULL,
        duplicate_of int,  -- the number of the record that is kept
        retrieved boolean,
        abstract_votes smallint NOT NULL DEFAULT 0,
        abstract_decision text CHECK (abstract_decision IN ('include', 'exclude')),
        abstract_reason text NOT NULL DEFAULT '',
        abstract_decided_by text,
        fulltext_votes smallint NOT NULL DEFAULT 0,
        fulltext_decision text CHECK (fulltext_decision IN ('include', 'exclude')),
        fulltext_reason text NOT NULL DEFAULT '',
        fulltext_decided_by text,
        words tsvector GENERATED ALWAYS AS (to_tsvector('english', title || ' ' || abstract)) STORED,
        embedding vector(384),
        UNIQUE (review_id, number)
    );
    CREATE INDEX ON {NAME}_records (org_id, review_id, id);
    CREATE INDEX ON {NAME}_records (review_id, id) WHERE embedding IS NULL AND duplicate_of IS NULL;
    CREATE INDEX ON {NAME}_records (review_id, id) WHERE duplicate_of IS NOT NULL;

    CREATE TABLE {NAME}_votes (
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        record_id uuid NOT NULL REFERENCES {NAME}_records ON DELETE CASCADE,
        stage text NOT NULL CHECK (stage IN ('abstract', 'fulltext')),
        user_id uuid NOT NULL,  -- kept when a person leaves: the vote still counts
        reviewer text NOT NULL,
        decision text NOT NULL CHECK (decision IN ('include', 'maybe', 'exclude')),
        reason text NOT NULL,
        voted_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (record_id, stage, user_id)
    );
    CREATE INDEX ON {NAME}_votes (org_id);

    CREATE TABLE {NAME}_opinions (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        record_id uuid NOT NULL UNIQUE REFERENCES {NAME}_records ON DELETE CASCADE,
        status text NOT NULL DEFAULT 'working' CHECK (status IN ('working', 'ready', 'failed')),
        opinion jsonb,
        error text,
        requested_by text NOT NULL
    );
    CREATE INDEX ON {NAME}_opinions (org_id);

    CREATE TABLE {NAME}_checks (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        review_id uuid NOT NULL REFERENCES {NAME}_reviews ON DELETE CASCADE,
        population int NOT NULL,
        sample int[] NOT NULL,
        decided int[] NOT NULL,  -- records that had a decision when the sample was drawn
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ON {NAME}_checks (org_id, review_id, id DESC);
    CREATE INDEX ON {NAME}_checks (review_id);

    -- One order per person: it is learned from their own votes, so it must not be shown to anybody else.
    CREATE TABLE {NAME}_rankings (
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        review_id uuid NOT NULL REFERENCES {NAME}_reviews ON DELETE CASCADE,
        user_id uuid NOT NULL,
        run int NOT NULL DEFAULT 1,
        status text NOT NULL DEFAULT 'working' CHECK (status IN ('working', 'ready', 'failed')),
        method text NOT NULL DEFAULT 'import order',
        numbers int[] NOT NULL DEFAULT '{{}}',
        records int NOT NULL,
        embedded int NOT NULL,
        labels int NOT NULL,
        PRIMARY KEY (review_id, user_id),
        FOREIGN KEY (org_id, user_id) REFERENCES memberships ON DELETE CASCADE
    );
    CREATE INDEX ON {NAME}_rankings (org_id, user_id);

    CREATE TABLE {NAME}_queries (
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        text text NOT NULL,
        embedding vector(384),
        used_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (org_id, text)
    );
    """)
    for table in TABLES:
        op.execute(f"""
        ALTER TABLE {NAME}_{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY own_organization ON {NAME}_{table} TO app
            USING (org_id = nullif(current_setting('app.org_id', true), '')::uuid)
            WITH CHECK (org_id = nullif(current_setting('app.org_id', true), '')::uuid);
        """)


def downgrade() -> None:
    op.execute(f"DROP TABLE {', '.join(f'{NAME}_{t}' for t in reversed(TABLES))}")
