-- One number that moves whenever shop data changes, so the bot downloads a shop again only after an edit.
-- A table row, not a sequence: readers see the new number only once the edit itself is committed.
create table public.kb_version (
  id boolean primary key default true check (id),
  version bigint not null default 1
);
insert into public.kb_version default values;

alter table public.kb_version enable row level security;
revoke all on public.kb_version from anon, authenticated;
grant select on public.kb_version to anon;
create policy kb_version_public_read on public.kb_version for select to anon using (true);

create function public.bump_kb_version() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  update public.kb_version set version = version + 1 where id;
  return null;
end;
$$;
revoke all on function public.bump_kb_version() from public, anon, authenticated;

create trigger bot_products_bump_kb_version
after insert or update or delete or truncate on public.bot_products
for each statement execute function public.bump_kb_version();

create trigger bot_faqs_bump_kb_version
after insert or update or delete or truncate on public.bot_faqs
for each statement execute function public.bump_kb_version();
