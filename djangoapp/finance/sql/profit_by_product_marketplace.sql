-- Profit for a period by product and marketplace, with subtotals and a grand total.
--
-- Parameters: %(date_from)s and %(date_to)s, both inclusive.
--
-- Revenue is sales minus returns, each counted on its own date. Cost is the sum
-- of FIFO write-offs dated within the period: returns write off negative units.
-- Expenses are counted on their date; those caused by a sale carry its date.
--
-- The "level" column tells the rows apart: "pair" for product x marketplace,
-- "product" and "marketplace" for subtotals, "total" for the grand total.
-- The grand total row is always present, even for a period with no operations.
-- Margin is a percentage of revenue, NULL when there is no positive revenue.
WITH amounts AS (
    SELECT sale.product_id, sale.marketplace_id,
           sale.quantity * sale.unit_price AS revenue, 0 AS cost, 0 AS expenses
    FROM inventory_sale AS sale
    WHERE sale.date BETWEEN %(date_from)s AND %(date_to)s

    UNION ALL

    SELECT sale.product_id, sale.marketplace_id,
           -sale_return.quantity * sale.unit_price, 0, 0
    FROM inventory_salereturn AS sale_return
    JOIN inventory_sale AS sale ON sale.id = sale_return.sale_id
    WHERE sale_return.date BETWEEN %(date_from)s AND %(date_to)s

    UNION ALL

    SELECT sale.product_id, sale.marketplace_id,
           0, allocation.quantity * allocation.unit_cost, 0
    FROM inventory_fifoallocation AS allocation
    JOIN inventory_sale AS sale ON sale.id = allocation.sale_id
    WHERE allocation.date BETWEEN %(date_from)s AND %(date_to)s

    UNION ALL

    SELECT expense.product_id, expense.marketplace_id,
           0, 0, expense.amount
    FROM finance_expense AS expense
    WHERE expense.date BETWEEN %(date_from)s AND %(date_to)s
),
totals AS (
    SELECT CASE GROUPING(product.id, marketplace.id)
               WHEN 0 THEN 'pair'
               WHEN 1 THEN 'product'
               WHEN 2 THEN 'marketplace'
               ELSE 'total'
           END AS level,
           product.id AS product_id,
           product.name AS product_name,
           marketplace.id AS marketplace_id,
           marketplace.name AS marketplace_name,
           COALESCE(SUM(amounts.revenue), 0) AS revenue,
           COALESCE(SUM(amounts.cost), 0) AS cost,
           COALESCE(SUM(amounts.expenses), 0) AS expenses
    FROM amounts
    JOIN catalog_product AS product ON product.id = amounts.product_id
    JOIN catalog_marketplace AS marketplace ON marketplace.id = amounts.marketplace_id
    GROUP BY GROUPING SETS (
        (product.id, product.name, marketplace.id, marketplace.name),
        (product.id, product.name),
        (marketplace.id, marketplace.name),
        ()
    )
)
SELECT level, product_id, product_name, marketplace_id, marketplace_name,
       revenue, cost, expenses,
       revenue - cost - expenses AS profit,
       CASE WHEN revenue > 0 THEN ROUND(100 * (revenue - cost - expenses) / revenue, 1) END AS margin
FROM totals
ORDER BY level, revenue - cost - expenses DESC, product_name, marketplace_name;
