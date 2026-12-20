CREATE TABLE IF NOT EXISTS claude_usage (
    id uuid PRIMARY KEY,
    model text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    input_tokens bigint,
    output_tokens bigint,
    cost numeric NOT NULL
);
