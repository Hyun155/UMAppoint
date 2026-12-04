create table if not exists public.app_credentials (
  user_id uuid primary key references public.profiles(id) on delete cascade,
  password_hash text not null,
  created_at timestamptz not null default now()
);
--> statement-breakpoint
alter table public.app_credentials enable row level security;
--> statement-breakpoint
revoke all on public.app_credentials from public, anon, authenticated;
