create table if not exists public.platform_shipping_policies (
  p_id smallint primary key references public.platforms(p_id),
  dispatch_business_days_only boolean not null,
  excluded_weekdays smallint[] not null,
  excluded_holiday_types text[] not null,
  business_day_rule_th text not null
);

create table if not exists public.platform_shipping_methods (
  p_id smallint not null references public.platforms(p_id),
  method_code text not null,
  display_name_th text not null,
  display_order smallint not null,
  dispatch_rule_th text,
  same_day_order_window_start time,
  same_day_order_cutoff time,
  same_day_promise_rule_th text,
  after_cutoff_rule_th text,
  service_availability_rule_th text,
  fulfillment_note_th text,
  metro_min_days smallint,
  metro_max_days smallint,
  province_min_days smallint,
  province_max_days smallint,
  remote_extra_min_days smallint,
  remote_extra_max_days smallint,
  campaign_extra_min_days smallint,
  campaign_extra_max_days smallint,
  transit_day_basis text not null default 'unspecified',
  primary key (p_id, method_code)
);

alter table public.platform_shipping_policies enable row level security;
alter table public.platform_shipping_methods enable row level security;
grant select on public.platform_shipping_policies, public.platform_shipping_methods to anon;
create policy platform_shipping_policies_read on public.platform_shipping_policies
  for select to anon using (true);
create policy platform_shipping_methods_read on public.platform_shipping_methods
  for select to anon using (true);

insert into public.platform_shipping_policies
  (p_id, dispatch_business_days_only, excluded_weekdays, excluded_holiday_types, business_day_rule_th)
select p_id, true, array[0,6]::smallint[], array['public_holiday','festive_holiday'],
  'ทางร้านให้บริการจัดส่งสินค้าเฉพาะวันทำการเท่านั้น ไม่รวมวันเสาร์ วันอาทิตย์ วันหยุดนักขัตฤกษ์ และวันหยุดเทศกาล'
from public.platforms where code = 'shopee'
on conflict (p_id) do update set
  dispatch_business_days_only = excluded.dispatch_business_days_only,
  excluded_weekdays = excluded.excluded_weekdays,
  excluded_holiday_types = excluded.excluded_holiday_types,
  business_day_rule_th = excluded.business_day_rule_th;

with shopee as (select p_id from public.platforms where code = 'shopee'),
methods (method_code, display_name_th, display_order, dispatch_rule_th,
         same_day_order_window_start, same_day_order_cutoff, same_day_promise_rule_th,
         after_cutoff_rule_th, service_availability_rule_th, fulfillment_note_th,
         metro_min_days, metro_max_days, province_min_days, province_max_days) as (
  values
    ('spx_express','SPX Express',1,null,null::time,null::time,null,null,null,null,1,2,3,5),
    ('standard_delivery','Standard Delivery - ส่งธรรมดาในประเทศ',2,null,null,null,null,null,null,null,1,2,3,5),
    ('express_delivery','Express Delivery - ส่งด่วน',3,null,null,'12:00'::time,
     'สั่งก่อนเที่ยงในวันทำการ คาดว่าจะได้รับภายในวันเดียวกันเมื่อไรเดอร์เข้ารับสินค้า',
     'สั่งหลังเที่ยง คาดว่าจะได้รับในวันทำการถัดไป',
     'ให้บริการเฉพาะวันทำการ จันทร์ถึงศุกร์',
     'ร้านเตรียมสินค้าและรอไรเดอร์รับงานและเข้ารับสินค้า',null,null,null,null),
    ('instant_delivery','Instant Delivery - ส่งทันที',4,null,'10:00'::time,'16:00'::time,
     'สั่งในช่วง 10.00–16.00 น. ของวันทำการ คาดว่าจะได้รับภายในวันเดียวกันเมื่อไรเดอร์เข้ารับสินค้า',
     'สั่งหลัง 16.00 น. คาดว่าจะได้รับในวันทำการถัดไป',
     'ให้บริการเฉพาะวันทำการ',
     'ร้านเตรียมสินค้าและรอไรเดอร์รับงานและเข้ารับสินค้า',null,null,null,null),
    ('jnt_express','J&T Express',5,'จัดส่งตามลำดับคิวในวันทำการถัดไปหลังจากสั่งซื้อ',null,null,null,null,null,null,1,2,3,5),
    ('flash_express','Flash Express',6,'จัดส่งตามลำดับคิวในวันทำการถัดจากวันที่สั่งซื้อ',null,null,null,null,null,null,1,2,3,5),
    ('lex_th','LEX TH',7,null,null,null,null,null,null,null,1,2,3,5)
)
insert into public.platform_shipping_methods
  (p_id, method_code, display_name_th, display_order, dispatch_rule_th,
   same_day_order_window_start, same_day_order_cutoff, same_day_promise_rule_th,
   after_cutoff_rule_th, service_availability_rule_th, fulfillment_note_th,
   metro_min_days, metro_max_days, province_min_days, province_max_days,
   remote_extra_min_days, remote_extra_max_days, campaign_extra_min_days, campaign_extra_max_days)
select shopee.p_id, methods.*, case when metro_min_days is null then null else 1 end,
  case when metro_min_days is null then null else 2 end,
  case when metro_min_days is null then null else 2 end,
  case when metro_min_days is null then null else 3 end
from shopee cross join methods
on conflict (p_id, method_code) do update set
  display_name_th = excluded.display_name_th,
  display_order = excluded.display_order,
  dispatch_rule_th = excluded.dispatch_rule_th,
  same_day_order_window_start = excluded.same_day_order_window_start,
  same_day_order_cutoff = excluded.same_day_order_cutoff,
  same_day_promise_rule_th = excluded.same_day_promise_rule_th,
  after_cutoff_rule_th = excluded.after_cutoff_rule_th,
  service_availability_rule_th = excluded.service_availability_rule_th,
  fulfillment_note_th = excluded.fulfillment_note_th,
  metro_min_days = excluded.metro_min_days,
  metro_max_days = excluded.metro_max_days,
  province_min_days = excluded.province_min_days,
  province_max_days = excluded.province_max_days,
  remote_extra_min_days = excluded.remote_extra_min_days,
  remote_extra_max_days = excluded.remote_extra_max_days,
  campaign_extra_min_days = excluded.campaign_extra_min_days,
  campaign_extra_max_days = excluded.campaign_extra_max_days;
