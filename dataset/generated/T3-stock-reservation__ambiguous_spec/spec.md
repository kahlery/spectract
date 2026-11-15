# Feature Specification: Stock reservation

**Feature branch**: `003-stock-reservation`
**Status**: Draft

## User Scenarios

During checkout the shop holds the ordered articles so that nobody else can buy them in the meantime.

## Functional Requirements

- **FR-1** (BR-1): Reserving MUST reduce the available quantity of the SKU by the reserved quantity.
  - **AC-1**: Given 10 units in stock, when 3 units are reserved, then 7 units are available.
- **FR-2** (BR-2): A reservation exceeding the available quantity MUST be rejected with an OutOfStockError and MUST NOT change the stock.
  - **AC-2**: Given 2 units in stock, when 3 units are reserved, then the request is rejected and 2 units remain available.
- **FR-3** (BR-3): A reservation MUST expire 15 minutes after it was created and return its quantity.
  - **AC-3**: Given a reservation of 4 units out of 10, when 15 minutes have passed, then 10 units are available.
  - **AC-4**: Given a reservation of 4 units out of 10, when 15 minutes have passed, then 6 units are available.
- **FR-4** (BR-4): Only positive whole quantities MUST be accepted.
  - **AC-5**: Given a reservation request for 0 units, then the request is rejected.
- **FR-5** (BR-5): Releasing a reservation MUST return its quantity immediately.
  - **AC-6**: Given a reservation of 4 units out of 10, when it is released, then 10 units are available.
