alter table public.bot_products add column if not exists brand text;

comment on column public.bot_products.brand is
  'Brand verified from the product source; null when the source does not establish a brand.';

update public.bot_products
set category = lower(category)
where category is not null and category <> lower(category);

alter table public.bot_products
  add constraint bot_products_category_lowercase
  check (category is null or category = lower(category));

create or replace function public.normalize_bot_product_category()
returns trigger language plpgsql as $$
begin
  if new.category is not null then
    new.category := lower(new.category);
  end if;
  return new;
end;
$$;

create trigger bot_products_normalize_category
before insert or update of category on public.bot_products
for each row execute function public.normalize_bot_product_category();
