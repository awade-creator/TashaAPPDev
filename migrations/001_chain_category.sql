BEGIN;
ALTER TABLE public.chain_steps ADD COLUMN IF NOT EXISTS category VARCHAR(100);
CREATE INDEX IF NOT EXISTS ix_chain_steps_category ON public.chain_steps (category);
COMMIT;
