-- AI usage reports the usage hub did not take. The bot sends them again later.
create table if not exists bot_private.ai_usage_outbox (
  id bigint generated always as identity primary key,
  event jsonb not null,
  created_at timestamptz not null default now(),
  claimed_at timestamptz
);
alter table bot_private.ai_usage_outbox enable row level security;

create or replace function public.bot_ai_usage_outbox(
  p_app_token text, p_action text, p_payload jsonb default '{}'::jsonb
) returns jsonb language plpgsql security definer set search_path = '' as $$
declare
  v_result jsonb;
begin
  if not exists (select 1 from bot_private.admin_gate where id = true
    and token_sha256 = encode(extensions.digest(coalesce(p_app_token,''),'sha256'),'hex')) then
    raise exception 'not authorized' using errcode = '28000';
  end if;
  if p_action = 'save' then
    if jsonb_typeof(p_payload->'event') is distinct from 'object' or length(p_payload::text) > 20000 then
      raise exception 'invalid event' using errcode = '22023';
    end if;
    insert into bot_private.ai_usage_outbox(event) values (p_payload->'event');
    return jsonb_build_object('ok', true);
  end if;
  if p_action = 'claim' then
    -- Two workers never hold the same report. One the hub refuses again goes to the back of the queue.
    update bot_private.ai_usage_outbox set claimed_at = now()
      where id = (select id from bot_private.ai_usage_outbox
        where claimed_at is null or claimed_at < now() - interval '5 minutes'
        order by claimed_at nulls first, id limit 1 for update skip locked)
      returning jsonb_build_object('id', id, 'event', event) into v_result;
    return v_result;
  end if;
  if p_action = 'done' then
    delete from bot_private.ai_usage_outbox where id = (p_payload->>'id')::bigint;
    return jsonb_build_object('ok', true);
  end if;
  raise exception 'invalid action' using errcode = '22023';
end;
$$;
revoke all on function public.bot_ai_usage_outbox(text, text, jsonb) from public;
grant execute on function public.bot_ai_usage_outbox(text, text, jsonb) to anon;
