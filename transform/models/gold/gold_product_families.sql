-- Same product, several barcodes (pack sizes): Khetika Makhana 100 g and 200 g, Parle-G 800 g
-- and 250 g. Without this, one product takes three podium spots. A family needs ALL of:
--   1. the same shelf and the same brand owner (macro same_brand_owner): the same brand once
--      spaces, punctuation and accents are ignored, lookalike brands on one GS1 company prefix
--      (first 7 digits), or a missing brand on the same 10-digit barcode stem
--   2. the same nutrition per 100 g on every core value up to rounding (macro same_value: 1% or
--      0.05 g, so 377.14 = 377 kcal), with at least 5 of 7 known
--      (a reformulated recipe is a different product; sparse labels match too easily)
--   3. near-identical names once pack sizes and packaging words are stripped: >= 75% word overlap
--      ("parle g" vs "parle g gold" is 67%: Gold is a different biscuit, so it stays apart)
--      (M6 data: identical nutrition alone merged "almonds" with "roasted cashews" and
--      "chocolate milk" with "cold coffee": copied labels on OFF, different products)
-- LABEL VERSIONS join a family too (M6, user call "newest label wins"): same shelf, same brand, the
-- SAME name once pack sizes are stripped, and the same RECIPE. OFF keeps old barcodes and old
-- labels alive (Milky Mist High Protein Paneer: 7 g fat on the 2026 label, 9 g on a 2025 one), and
-- two rows of one product on a leaderboard read as a bug. Same recipe = the share of energy from
-- protein, fat and carbs differs by <= 12 points each (M6 review): a label typed per serving
-- shrinks every value alike, so its shares match, while a generic name hides real variants
-- (Avvatar "Whey Protein" at 62.5 vs 77 g protein, Milky Mist "Paneer" regular vs high-protein)
-- whose shares don't. A name that is only the brand, or no name at all, never links.
-- Families are connected groups of such pairs. family_id = smallest barcode. The representative
-- (the one row leaderboards rank) is chosen in this order:
--   1. a complete label (protein and kcal known), so a family never drops off a leaderboard
--   2. not a label typed per serving (energy floor, or under half the family's kcal)
--   3. the NEWEST label: the latest OFF edit among members sharing its nutrition
--   4. the most complete label among those packs, then the newest edit, then the barcode

with recursive base as (
    select
        s.code,
        g.category,
        -- spelling-insensitive: "Super You" = "Superyou" = "SUPERYOU", "Nestlé" = "Nestle" (user report)
        regexp_replace(lower(strip_accents(split_part(coalesce(s.brand, ''), ',', 1))), '[^a-z0-9]', '', 'g')
            as brand_key,
        -- the barcode's first 10 digits: the GS1 company prefix (7-10 digits) plus, for shorter
        -- prefixes, the start of the item number, so equal stems mean the same brand owner even
        -- when OFF's brand is missing or misspelt (Thums Up / Thumps up / thumsup). 13 digits
        -- only, and not 2xx: those are in-store codes any shop can assign.
        -- '3948...' barcodes are a corrupted copy of India's '8901...' (168 of 222 have an 8901 twin
        -- with the same remaining digits on OFF: Sprite, Thums Up, Pazzta), so they share its owner
        case when length(s.code) = 13 and s.code not like '2%'
            then left(case when s.code like '3948%' then '8901' || substr(s.code, 5) else s.code end, 10)
        end as stem,
        -- the first 7 digits: country code plus the shortest GS1 company prefix (AS-IT-IS is
        -- 8904221). Different owners can share it, so it only counts with a lookalike brand.
        case when length(s.code) = 13 and s.code not like '2%'
            then left(case when s.code like '3948%' then '8901' || substr(s.code, 5) else s.code end, 7)
        end as prefix7,
        -- pack sizes, packaging words and punctuation out: "Horlicks Malt 500g Pet" -> "horlicks malt"
        trim(regexp_replace(regexp_replace(regexp_replace(lower(s.name),
            '\b\d+(\.\d+)?\s*(g|gm|gms|gram|grams|kg|ml|l|ltr|litre|litres|pcs|pc|pieces|x)\b|\bpack of \d+\b|\b\d+\s*[x*×]|[x*×]\s*\d+\b|\(\s*\d+\s*\)|[^a-z0-9 ]+',
            ' ', 'g'), '\b(pet|jar|pouch|box|pack|tin|bottle|refill|bag|carton|can|combo)\b', ' ', 'g'),
            '\s+', ' ', 'g')) as name_key,
        -- the name's words minus the brand's ("kissan mixed fruit jam", brand Kissan -> mixed, fruit,
        -- jam): a brand word in one name and not the other says nothing about the product. Also out
        -- (user report, 10 Dec 2026: same products ranked twice): words of EVERY listed brand, a
        -- word that is a brand written without spaces ("superyou"), sizes stuck to a word
        -- ("Moti125ml" -> moti) and filler words that never tell two products apart (and, n, with,
        -- flavour, drink, original, taste, classic)
        list_filter(
            string_split(trim(regexp_replace(regexp_replace(regexp_replace(
                regexp_replace(regexp_replace(lower(strip_accents(s.name)), '([a-z])([0-9])', '\1 \2', 'g'),
                    '([0-9])([a-z])', '\1 \2', 'g'),
                '\b\d+(\.\d+)?\s*(g|gm|gms|gram|grams|kg|ml|l|ltr|litre|litres|pcs|pc|pieces|x)\b|\bpack of \d+\b|\b\d+\s*[x*×]|[x*×]\s*\d+\b|\(\s*\d+\s*\)|[^a-z0-9 ]+',
                ' ', 'g'),
                '\b(pet|jar|pouch|box|pack|tin|bottle|refill|bag|carton|can|combo|and|n|with|the|of|flavour|flavoured|flavor|flavored|flv|drink|original|taste|classic)\b',
                ' ', 'g'),
                '\s+', ' ', 'g')), ' '),
            lambda w: w <> ''
                and not list_contains(
                    string_split(regexp_replace(lower(strip_accents(coalesce(s.brand, ''))), '[^a-z0-9 ]+', ' ', 'g'), ' '), w)
                and not list_contains(
                    list_transform(string_split(lower(strip_accents(coalesce(s.brand, ''))), ','),
                        lambda b: regexp_replace(b, '[^a-z0-9]', '', 'g')), w)
        ) as name_tokens,
        list_distinct(name_tokens) as name_words,
        -- the words joined in name order: "pro biotic paneer" = "probiotic paneer" (list_distinct
        -- does not keep order, so this is built from the tokens before de-duplicating)
        array_to_string(name_tokens, '') as name_compact,
        s.protein_100g, s.kcal_100g, s.sugars_100g, s.sodium_mg_100g, s.fat_100g, s.carbs_100g, s.sat_fat_100g,
        (s.protein_100g is not null)::int + (s.kcal_100g is not null)::int + (s.sugars_100g is not null)::int
            + (s.sodium_mg_100g is not null)::int + (s.fat_100g is not null)::int
            + (s.carbs_100g is not null)::int + (s.sat_fat_100g is not null)::int as known,
        (s.fiber_100g is not null)::int + (s.trans_fat_100g is not null)::int + (s.nova_group is not null)::int
            + (s.additives_n is not null)::int + (s.ingredients_text is not null)::int as extra_known,
        s.source_modified_at,
        s.name_text <> '' as has_name,  -- silver shows a nameless row as 'Unnamed product'
        -- energy shares (4/9/4 kcal per g), comparable across per-100 g and per-serving labels
        case when s.protein_100g is not null and s.fat_100g is not null and s.carbs_100g is not null
                and 4 * s.protein_100g + 9 * s.fat_100g + 4 * s.carbs_100g > 0
            then 4 * s.protein_100g / (4 * s.protein_100g + 9 * s.fat_100g + 4 * s.carbs_100g) end as protein_share,
        case when s.protein_100g is not null and s.fat_100g is not null and s.carbs_100g is not null
                and 4 * s.protein_100g + 9 * s.fat_100g + 4 * s.carbs_100g > 0
            then 9 * s.fat_100g / (4 * s.protein_100g + 9 * s.fat_100g + 4 * s.carbs_100g) end as fat_share,
        -- same tests as gold_products.energy_untrusted: such a label must not stand for the family
        {{ macros_exceed_energy('s') }} or coalesce(
            (s.kcal_100g < c.min_kcal_100g
             or (4 * s.protein_100g + 4 * s.carbs_100g + 9 * s.fat_100g < c.min_kcal_100g
                 and 4 * s.protein_100g + 4 * s.carbs_100g + 9 * s.fat_100g < 0.6 * s.kcal_100g))
            and not coalesce(regexp_matches(s.name_text, c.kcal_floor_exempt_pattern), false),
            false
        ) as energy_untrusted
    from {{ ref('silver_products') }} as s
    inner join {{ ref('gold_product_categories') }} as g on s.code = g.code
    inner join {{ ref('categories') }} as c on g.category = c.category
),

candidates as (
    select * from base
    where (brand_key <> '' or stem is not null) and known >= 5 and category <> 'Other' and name_key <> ''
        and has_name
),

-- same label (pack sizes, copies): same shelf and brand, and every core value known on BOTH
-- labels equal, at least 5 of them (a value missing on one side is no conflict: user report,
-- Kissan "fruit jam" with sat fat N/A vs "kissan mixed fruit jam" with 0 g). Names: >= 75% of
-- words shared, or one name inside the other with one extra word ("fruit jam" in "mixed fruit
-- jam"); brand words don't count. Identical nutrition (up to rounding, macro same_value) keeps real variants apart (Parle-G vs Parle-G Gold).
pairs as (
    select
        a.code as a, b.code as b, a.name_words as aw, b.name_words as bw,
        a.name_compact = b.name_compact as same_compact,
        a.name_key as an, b.name_key as bn,
        {{ same_value('a.protein_100g', 'b.protein_100g') }}
        and {{ same_value('a.kcal_100g', 'b.kcal_100g') }}
        and {{ same_value('a.sugars_100g', 'b.sugars_100g') }}
        and {{ same_value('a.sodium_mg_100g', 'b.sodium_mg_100g') }}
        and {{ same_value('a.fat_100g', 'b.fat_100g') }}
        and {{ same_value('a.carbs_100g', 'b.carbs_100g') }}
        and {{ same_value('a.sat_fat_100g', 'b.sat_fat_100g') }}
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
        and {{ same_brand_owner('a', 'b') }}
),

edges as (
    select a, b
    from pairs
    where no_conflict and shared >= 5
        -- a name that is only the brand ("Sprite", "Nutella") links only to the same bare name with
        -- the same label: identical nutrition says it is the same product (versions never link it)
        and (len(aw) = 0 and len(bw) = 0 and an = bn
        or len(aw) > 0 and len(bw) > 0 and (
            len(list_intersect(aw, bw)) >= 0.75 * len(list_distinct(list_concat(aw, bw)))
            or same_compact  -- "pro biotic" = "probiotic"
            -- one name inside the other, differing by ONE word ("fruit jam" / "mixed fruit jam"); the
            -- shorter needs 2+ words: "parle g" ({g}) inside "parle g gold" is another biscuit, and a
            -- generic "good day" would chain the butter and cashew cookies together
            or (list_has_all(aw, bw) and len(bw) >= 2 and len(aw) - len(bw) <= 1)
            or (list_has_all(bw, aw) and len(aw) >= 2 and len(bw) - len(aw) <= 1)
        ))
),

-- label versions: same shelf, brand and stripped name, and the same recipe (energy shares)
named as (
    select
        *,
        -- same words once pack sizes, multipack counts ("5*117g (4)") and brand words are out:
        -- "Britannia Marie Gold" = "Marie gold 5*117g (4)" (user report)
        list_sort(name_words) as name_sig,
        protein_share is not null as comparable
    from base
    where (brand_key <> '' or stem is not null) and category <> 'Other' and has_name
        -- a name that is only the brand ("Maggi", "Sprite") is empty here: it says nothing
        -- about WHICH product, so it never links
        and len(name_words) > 0
),

versions as (
    select a.code as a, b.code as b
    from named as a
    inner join named as b
        on a.code < b.code
        and a.category = b.category
        and {{ same_brand_owner('a', 'b') }}
        and (a.name_sig = b.name_sig or a.name_compact = b.name_compact)
    where a.comparable and b.comparable
        and abs(a.protein_share - b.protein_share) <= 0.12
        and abs(a.fat_share - b.fat_share) <= 0.12
        -- the carb share is 1 - the other two, so it differs by at most their sum: check it too
        and abs((1 - a.protein_share - a.fat_share) - (1 - b.protein_share - b.fat_share)) <= 0.12
    union all
    -- a label without fat or carbs can't be compared: it joins ONE same-name row (the smallest
    -- comparable barcode, else the smallest barcode), so it can never bridge two recipes
    select a.code, min(b.code) filter (where b.comparable) as b
    from named as a
    inner join named as b
        on a.code <> b.code
        and a.category = b.category
        and {{ same_brand_owner('a', 'b') }}
        and (a.name_sig = b.name_sig or a.name_compact = b.name_compact)
    where not a.comparable
    group by a.code
    having count(*) filter (where b.comparable) > 0
    union all
    select a.code, min(b.code) as b
    from named as a
    inner join named as b
        on a.code < b.code
        and a.category = b.category
        and {{ same_brand_owner('a', 'b') }}
        and (a.name_sig = b.name_sig or a.name_compact = b.name_compact)
    where not a.comparable and not b.comparable
        -- only when the name has no comparable label at all (else the branch above applies)
        and not exists (
            select 1 from named as c
            where c.comparable and c.category = a.category
                and {{ same_brand_owner('c', 'a') }}
                and (c.name_sig = a.name_sig or c.name_compact = a.name_compact)
        )
    group by a.code
),

-- reviewed manual links (seed family_links): duplicates no rule can safely match. Same shelf
-- only, so a link can never put two shelves in one family
manual as (
    select l.code as a, l.same_as as b
    from {{ ref('family_links') }} as l
    inner join base as x on l.code = x.code
    inner join base as y on l.same_as = y.code and x.category = y.category
),

undirected as (
    select a, b from manual
    union all
    select b, a from manual
    union all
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
        -- under half the family's energy: a per-serving label on a shelf with no energy floor
        -- (Eat Better laddoos at 49 kcal next to 499) must not stand for the family
        coalesce(b.kcal_100g < 0.5 * max(b.kcal_100g) over (partition by coalesce(f.family_id, b.code)), false)
            as scaled_down,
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
            order by core_complete desc, not energy_untrusted desc, not scaled_down desc,
                label_modified_at desc nulls last,
                known + extra_known desc, source_modified_at desc nulls last, code
        ) = 1 as is_family_rep
    from members
)

select code, family_id, family_size::integer as family_size, is_family_rep from ranked
