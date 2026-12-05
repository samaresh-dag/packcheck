-- Same product, several barcodes (pack sizes): Khetika Makhana 100 g and 200 g, Parle-G 800 g
-- and 250 g. Without this, one product takes three podium spots. A family needs ALL of:
--   1. the same shelf and the same brand (first of OFF's comma-separated brands)
--   2. identical nutrition per 100 g on every core value, with at least 5 of 7 known
--      (a reformulated recipe is a different product; sparse labels match too easily)
--   3. near-identical names once pack sizes and packaging words are stripped: >= 75% word overlap
--      ("parle g" vs "parle g gold" is 67%: Gold is a different biscuit, so it stays apart)
--      (M6 data: identical nutrition alone merged "almonds" with "roasted cashews" and
--      "chocolate milk" with "cold coffee": copied labels on OFF, different products)
-- LABEL VERSIONS join a family too (M6, user call "newest label wins"): same shelf, same brand and
-- the SAME name once pack sizes are stripped, whatever the nutrition. OFF keeps old barcodes and
-- old labels alive (Milky Mist High Protein Paneer: 7 g fat on the 2026 label, 9 g on a 2025
-- one), and two rows of one product on a leaderboard read as a bug. Exact name equality is the
-- guard: flavours and variants differ in name ("Parle G" vs "Parle G Gold" stay apart), and a
-- name that is only the brand never links.
-- Families are connected groups of such pairs. family_id = smallest barcode. The representative
-- (the one row leaderboards rank) is chosen in this order:
--   1. a complete label (protein and kcal known), so a family never drops off a leaderboard
--   2. the NEWEST label: the latest OFF edit among members sharing its nutrition
--   3. the most complete label among those packs, then the newest edit, then the barcode

with recursive base as (
    select
        s.code,
        g.category,
        lower(trim(split_part(coalesce(s.brand, ''), ',', 1))) as brand_key,
        -- pack sizes, packaging words and punctuation out: "Horlicks Malt 500g Pet" -> "horlicks malt"
        trim(regexp_replace(regexp_replace(regexp_replace(lower(s.name),
            '\b\d+(\.\d+)?\s*(g|gm|gms|gram|grams|kg|ml|l|ltr|litre|litres|pcs|pc|pieces|x)\b|\bpack of \d+\b|\b\d+\s*[x*×]|[x*×]\s*\d+\b|\(\s*\d+\s*\)|[^a-z0-9 ]+',
            ' ', 'g'), '\b(pet|jar|pouch|box|pack|tin|bottle|refill|bag|carton|can|combo)\b', ' ', 'g'),
            '\s+', ' ', 'g')) as name_key,
        -- the name's words minus the brand's ("kissan mixed fruit jam", brand Kissan -> mixed, fruit,
        -- jam): a brand word in one name and not the other says nothing about the product
        list_filter(
            list_distinct(string_split(trim(regexp_replace(regexp_replace(regexp_replace(lower(s.name),
                '\b\d+(\.\d+)?\s*(g|gm|gms|gram|grams|kg|ml|l|ltr|litre|litres|pcs|pc|pieces|x)\b|\bpack of \d+\b|\b\d+\s*[x*×]|[x*×]\s*\d+\b|\(\s*\d+\s*\)|[^a-z0-9 ]+',
                ' ', 'g'), '\b(pet|jar|pouch|box|pack|tin|bottle|refill|bag|carton|can|combo)\b', ' ', 'g'),
                '\s+', ' ', 'g')), ' ')),
            w -> w <> '' and not list_contains(
                string_split(regexp_replace(lower(split_part(coalesce(s.brand, ''), ',', 1)), '[^a-z0-9 ]+', ' ', 'g'), ' '), w)
        ) as name_words,
        s.protein_100g, s.kcal_100g, s.sugars_100g, s.sodium_mg_100g, s.fat_100g, s.carbs_100g, s.sat_fat_100g,
        (s.protein_100g is not null)::int + (s.kcal_100g is not null)::int + (s.sugars_100g is not null)::int
            + (s.sodium_mg_100g is not null)::int + (s.fat_100g is not null)::int
            + (s.carbs_100g is not null)::int + (s.sat_fat_100g is not null)::int as known,
        (s.fiber_100g is not null)::int + (s.trans_fat_100g is not null)::int + (s.nova_group is not null)::int
            + (s.additives_n is not null)::int + (s.ingredients_text is not null)::int as extra_known,
        s.source_modified_at,
        -- same test as gold_products.looks_per_serving: such a label must not stand for the family
        coalesce(
            (s.kcal_100g < c.min_kcal_100g
             or (4 * s.protein_100g + 4 * s.carbs_100g + 9 * s.fat_100g < c.min_kcal_100g
                 and 4 * s.protein_100g + 4 * s.carbs_100g + 9 * s.fat_100g < 0.6 * s.kcal_100g))
            and not coalesce(regexp_matches(s.name_text, c.kcal_floor_exempt_pattern), false),
            false
        ) as looks_per_serving
    from {{ ref('silver_products') }} as s
    inner join {{ ref('gold_product_categories') }} as g on s.code = g.code
    inner join {{ ref('categories') }} as c on g.category = c.category
),

candidates as (
    select * from base
    where brand_key <> '' and known >= 5 and category <> 'Other' and name_key <> ''
),

-- same label (pack sizes, copies): same shelf and brand, and every core value known on BOTH
-- labels equal, at least 5 of them (a value missing on one side is no conflict: user report,
-- Kissan "fruit jam" with sat fat N/A vs "kissan mixed fruit jam" with 0 g). Names: >= 75% of
-- words shared, or one name inside the other with one extra word ("fruit jam" in "mixed fruit
-- jam"); brand words don't count. Identical nutrition keeps real variants apart (Parle-G vs Parle-G Gold).
pairs as (
    select
        a.code as a, b.code as b, a.name_words as aw, b.name_words as bw,
        (a.protein_100g is null or b.protein_100g is null or a.protein_100g = b.protein_100g)
        and (a.kcal_100g is null or b.kcal_100g is null or a.kcal_100g = b.kcal_100g)
        and (a.sugars_100g is null or b.sugars_100g is null or a.sugars_100g = b.sugars_100g)
        and (a.sodium_mg_100g is null or b.sodium_mg_100g is null or a.sodium_mg_100g = b.sodium_mg_100g)
        and (a.fat_100g is null or b.fat_100g is null or a.fat_100g = b.fat_100g)
        and (a.carbs_100g is null or b.carbs_100g is null or a.carbs_100g = b.carbs_100g)
        and (a.sat_fat_100g is null or b.sat_fat_100g is null or a.sat_fat_100g = b.sat_fat_100g)
            as no_conflict,
        (a.protein_100g is not null and b.protein_100g is not null)::int
            + (a.kcal_100g is not null and b.kcal_100g is not null)::int
            + (a.sugars_100g is not null and b.sugars_100g is not null)::int
            + (a.sodium_mg_100g is not null and b.sodium_mg_100g is not null)::int
            + (a.fat_100g is not null and b.fat_100g is not null)::int
            + (a.carbs_100g is not null and b.carbs_100g is not null)::int
            + (a.sat_fat_100g is not null and b.sat_fat_100g is not null)::int as shared
    from candidates as a
    inner join candidates as b
        on a.code < b.code
        and a.category = b.category
        and a.brand_key = b.brand_key
),

edges as (
    select a, b
    from pairs
    where no_conflict and shared >= 5 and len(aw) > 0 and len(bw) > 0
        and (
            len(list_intersect(aw, bw)) >= 0.75 * len(list_distinct(list_concat(aw, bw)))
            -- one name inside the other, differing by ONE word ("fruit jam" / "mixed fruit jam"); the
            -- shorter needs 2+ words: "parle g" ({g}) inside "parle g gold" is another biscuit, and a
            -- generic "good day" would chain the butter and cashew cookies together
            or (list_has_all(aw, bw) and len(bw) >= 2 and len(aw) - len(bw) <= 1)
            or (list_has_all(bw, aw) and len(aw) >= 2 and len(bw) - len(aw) <= 1)
        )
),

-- label versions: same shelf, brand and stripped name; nutrition may differ
versions as (
    select a.code as a, b.code as b
    from base as a
    inner join base as b
        on a.code < b.code
        and a.category = b.category
        and a.brand_key = b.brand_key
        -- same words once pack sizes, multipack counts ("5*117g (4)") and brand words are out:
        -- "Britannia Marie Gold" = "Marie gold 5*117g (4)" (user report)
        and list_sort(a.name_words) = list_sort(b.name_words)
    where a.brand_key <> '' and a.category <> 'Other'
        -- a name that is only the brand ("Maggi", "Sprite") is empty here: it says nothing
        -- about WHICH product, so it never links
        and len(a.name_words) > 0
),

undirected as (
    select a, b from edges
    union all
    select b, a from edges
    union all
    select a, b from versions
    union all
    select b, a from versions
),

-- connected components: every member reaches its family's smallest barcode (UNION, not
-- UNION ALL, so the walk stops once nothing new is reached)
walk (code, root) as (
    select a, a from undirected
    union
    select w.code, u.b from walk as w inner join undirected as u on w.root = u.a
),

families as (
    select code, min(root) as family_id from walk group by code
),

members as (
    select
        b.*,
        coalesce(f.family_id, b.code) as family_id,
        b.protein_100g is not null and b.kcal_100g is not null as core_complete,
        -- one label = one nutrition signature; its recency is its newest member's OFF edit
        max(b.source_modified_at) over (
            partition by coalesce(f.family_id, b.code), b.protein_100g, b.kcal_100g, b.sugars_100g,
                b.sodium_mg_100g, b.fat_100g, b.carbs_100g, b.sat_fat_100g
        ) as label_modified_at
    from base as b
    left join families as f on b.code = f.code
),

ranked as (
    select
        code,
        family_id,
        count(*) over (partition by family_id) as family_size,
        row_number() over (
            partition by family_id
            order by core_complete desc, not looks_per_serving desc, label_modified_at desc nulls last,
                known + extra_known desc, source_modified_at desc nulls last, code
        ) = 1 as is_family_rep
    from members
)

select code, family_id, family_size::integer as family_size, is_family_rep from ranked
