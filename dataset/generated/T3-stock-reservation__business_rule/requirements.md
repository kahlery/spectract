# Stock reservation

Written by the product owner. Short description given to the coding agent:
"Hold stock for a customer while they complete checkout."

## Business requirements

- BR-1: Reserving stock reduces the available quantity of the article.
- BR-2: A reservation larger than the available quantity is rejected with an out-of-stock error and changes nothing.
- BR-3: A reservation expires 15 minutes after it was made; expired reservations give their quantity back.
- BR-4: Only positive whole quantities can be reserved.
- BR-5: Releasing a reservation gives its quantity back immediately.
