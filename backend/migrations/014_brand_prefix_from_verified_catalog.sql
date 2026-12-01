-- Infer a prefix only from brand names explicitly labeled in product descriptions.
-- No static brand dictionary is used. Unmatched rows remain null for data review.
alter table public.bot_products add column if not exists brand_source text;

update public.bot_products
set brand_source = 'description_label'
where brand is not null
  and brand_source is null
  and description ~* '(^|\n)\s*(brand|แบรนด์)\s*:';

with brands as (
  select lower(trim(brand)) as key, min(trim(brand)) as display
  from public.bot_products
  where brand_source = 'description_label'
  group by 1
), candidates as (
  select p.id, b.display,
         row_number() over (partition by p.id order by length(b.key) desc) as rank,
         count(*) over (partition by p.id) as choices
  from public.bot_products p
  join brands b on p.brand is null and (
    lower(p.name) = b.key
    or lower(p.name) like b.key || ' %'
    or lower(p.name) like b.key || '-%'
    or lower(p.name) like b.key || '(%'
  )
)
update public.bot_products p
set brand = c.display,
    brand_source = 'product_name_prefix_verified_lexicon'
from candidates c
where p.id = c.id and c.rank = 1 and c.choices = 1;
