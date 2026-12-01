-- Only the explicit brand label in the product source text is accepted.
-- Rows with no such label stay null for data review.
update public.bot_products
set brand = nullif(
  btrim(regexp_replace(
    trim((regexp_match(description,
      '(?:^|\n)\s*(?:brand|แบรนด์)\s*:\s*([^\n\r]+)', 'i'))[1]),
    '_x000d_$', '', 'i')),
  '')
where brand is null
  and description ~* '(^|\n)\s*(brand|แบรนด์)\s*:';
