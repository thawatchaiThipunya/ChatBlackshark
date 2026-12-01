-- For shops with a uniquely assigned source file, use a recurring product-name
-- prefix only when it also matches the shop-name prefix. No shop is hardcoded.
with unique_files as (
  select file_name
  from public.shop_files
  group by file_name
  having count(distinct (s_id::text || ':' || shop_id::text)) = 1
), scoped as (
  select p.id, p.name, s.shop_name,
         split_part(s.shop_name, ' ', 1) as shop_prefix
  from public.bot_products p
  join unique_files uf on uf.file_name = p.source->>'file'
  join public.shop_files sf on sf.file_name = uf.file_name
  join public.shopnames s on s.s_id = sf.s_id and s.shop_id = sf.shop_id
  where p.brand is null
), matches as (
  select *, count(*) over (partition by shop_name) as matching_rows
  from scoped
  where lower(name) = lower(shop_prefix)
     or lower(name) like lower(shop_prefix) || ' %'
     or lower(name) like lower(shop_prefix) || '-%'
)
update public.bot_products p
set brand = m.shop_prefix,
    brand_source = 'shop_name_and_product_prefix'
from matches m
where p.id = m.id and m.matching_rows >= 2;
