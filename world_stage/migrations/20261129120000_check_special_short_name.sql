ALTER TABLE year
    ADD CONSTRAINT year_special_short_name_format_check
    CHECK (special_short_name ~ '^[a-z][a-z0-9]*$');
