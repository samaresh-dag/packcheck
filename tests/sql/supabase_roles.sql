-- Vanilla Postgres shim that reproduces the Supabase defaults our schema must defend against:
--   1. the `anon` and `authenticated` roles exist;
--   2. Supabase runs ALTER DEFAULT PRIVILEGES ... GRANT ALL ON TABLES TO anon, authenticated,
--      so every new table in `public` starts fully writable by the web app's roles.
do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'anon') then
    create role anon nologin;
  end if;
  if not exists (select 1 from pg_roles where rolname = 'authenticated') then
    create role authenticated nologin;
  end if;
end
$$;
grant usage on schema public to anon, authenticated;
alter default privileges in schema public grant all on tables to anon, authenticated;
