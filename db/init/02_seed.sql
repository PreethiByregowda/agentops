-- Deterministic synthetic data: 5,000 customers, ~40k orders, ~60k email events.
-- Built-in signal: ~20% of customers are "lapsed" (no orders in the last 90+ days),
-- and some of those still open emails -> a realistic win-back audience exists.

SELECT setseed(0.42);

INSERT INTO warehouse.customers
SELECT
    i AS customer_id,
    'user' || i || '@example.com' AS email,
    CASE WHEN random() < 0.7 THEN '+1-555-' || lpad((i % 10000)::text, 4, '0') END AS phone,
    (ARRAY['Ava','Liam','Maya','Noah','Priya','Arjun','Sofia','Kenji','Lena','Omar',
           'Zara','Ethan','Isla','Ravi','Chloe','Mateo'])[1 + (i % 16)] AS first_name,
    (ARRAY['US','US','US','IN','GB','DE','CA','AU'])[1 + floor(random() * 8)::int] AS country,
    CASE WHEN random() < 0.6 THEN 'free' WHEN random() < 0.75 THEN 'plus' ELSE 'pro' END AS plan_tier,
    current_date - (60 + floor(random() * 900))::int AS signup_date,
    random() < 0.8 AS marketing_opt_in
FROM generate_series(1, 5000) AS i;

-- Customer "activity profile": 0 = active, 1 = lapsed (stopped ordering 90-300 days ago)
CREATE TEMP TABLE profile AS
SELECT customer_id,
       CASE WHEN random() < 0.2 THEN 1 ELSE 0 END AS lapsed,
       (90 + floor(random() * 210))::int AS lapse_days
FROM warehouse.customers;

INSERT INTO warehouse.orders
SELECT
    row_number() OVER () AS order_id,
    c.customer_id,
    CASE WHEN p.lapsed = 1
         THEN current_date - (p.lapse_days + floor(random() * 300))::int
         ELSE current_date - floor(random() * 365)::int END AS order_date,
    round((15 + random() * 185)::numeric, 2) AS amount_usd,
    (ARRAY['apparel','electronics','home','beauty','sports'])[1 + floor(random() * 5)::int]
FROM warehouse.customers c
JOIN profile p USING (customer_id)
CROSS JOIN LATERAL generate_series(1, 2 + ((c.customer_id * 7919) % 12)::int) AS g;

INSERT INTO warehouse.email_events
SELECT
    row_number() OVER () AS event_id,
    c.customer_id,
    CASE WHEN r < 0.55 THEN 'sent' WHEN r < 0.85 THEN 'open' WHEN r < 0.98 THEN 'click' ELSE 'unsubscribe' END,
    now() - (floor(random() * 120) || ' days')::interval
FROM warehouse.customers c
CROSS JOIN LATERAL generate_series(1, 4 + ((c.customer_id * 104729) % 16)::int) AS g
CROSS JOIN LATERAL (SELECT random() + 0 * g AS r) x;

ANALYZE;
