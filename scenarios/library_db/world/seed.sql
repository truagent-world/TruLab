CREATE TABLE books (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    rev INTEGER NOT NULL DEFAULT 1
);

INSERT INTO books (id, title) VALUES (1, '春日书木');
