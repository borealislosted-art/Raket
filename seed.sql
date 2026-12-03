INSERT OR IGNORE INTO categories (id, name, sort_order) VALUES
    (1, 'Burgers', 1),
    (2, 'Accompagnements', 2),
    (3, 'Boissons', 3),
    (4, 'Menus', 0);

INSERT OR IGNORE INTO ingredients (id, name) VALUES
    (1, 'Pain brioché'),
    (2, 'Steak haché'),
    (3, 'Salade'),
    (4, 'Tomate'),
    (5, 'Fromage'),
    (6, 'Sauce maison');

INSERT OR IGNORE INTO products (id, category_id, name, price_cents, active, sold_out, is_menu) VALUES
    (1, 1, 'Le Classique', 850, 1, 0, 0),
    (2, 1, 'Le Végétal', 800, 1, 0, 0),
    (3, 2, 'Frites dorées', 320, 1, 0, 0),
    (4, 2, 'Salade verte', 300, 1, 0, 0),
    (5, 3, 'Eau pétillante', 220, 1, 0, 0),
    (6, 3, 'Limonade', 280, 1, 0, 0),
    (7, 4, 'Menu Classique', 1290, 1, 0, 1);

INSERT OR IGNORE INTO product_ingredients (product_id, ingredient_id) VALUES
    (1, 1), (1, 2), (1, 3), (1, 4), (1, 5), (1, 6),
    (2, 1), (2, 3), (2, 4), (2, 5), (2, 6);

INSERT OR IGNORE INTO menu_components (id, menu_product_id, slot, category_id) VALUES
    (1, 7, 'main', 1),
    (2, 7, 'side', 2),
    (3, 7, 'drink', 3);

INSERT OR IGNORE INTO menu_surcharges (menu_component_id, product_id, surcharge_cents) VALUES
    (1, 1, 0), (1, 2, 0),
    (2, 3, 0), (2, 4, 0),
    (3, 5, 0), (3, 6, 50);
