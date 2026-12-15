# Garm Auto Sewa — Vehicle Rental & Booking Prototype

> **"Your Journey, Our Vehicles."**  
> Built for a Student STEM Project Exhibition using **Python, Flask, Jinja2, HTML5, Tailwind CSS, Flask-SQLAlchemy, Flask-Login, SQLite, and Werkzeug password hashing**.

---

## Tech Stack

- **Backend & Rendering**: Python 3.11+, Flask, Jinja2 server-side templates
- **Database & Auth**: SQLite (`instance/garm_auto_sewa.db`), Flask-SQLAlchemy, Flask-Login, Werkzeug security hashing
- **Styling**: Pure compiled Tailwind CSS (`static/css/styles.css`) — zero runtime JavaScript required

---

## Setup & Installation

```bash
cd garm-auto-sewa
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 seed.py
python3 app.py
```

By default `app.py` runs on port `5000` (or the `PORT` environment variable if provided).

---

## Demonstration Administrator Account (Exhibition Use Only)

Created automatically by `seed.py` (never exposed via public registration):

- **Email**: `admin@garmautosewa.edu.np`
- **Mobile**: `9800000001`
- **Password**: `AdminDemo@2025`

> **Security Notice**: These credentials are provided strictly for live STEM exhibition demonstrations. Change them via environment configuration or database update before any real deployment.

---

## Exhibition Demonstration Workflow (15-Step Walkthrough)

1. Open `/` to view the hero banner, vehicle search bar, categories, and featured fleet.
2. Click **Register** (`/register`) and create a new customer account (validated for unique email & mobile, password hashed in SQLite).
3. Log in on `/login` using the registered email or mobile number -> redirects to `/dashboard`.
4. Click **Browse Vehicles** (`/vehicles`) and filter by category or passenger capacity.
5. Click **View Details** on any vehicle (`/vehicles/<id>`).
6. Submit a booking request with pickup location, destination, and travel dates.
7. Confirm the newly created booking appears in `/my-bookings` with status **Pending**.
8. Click **Logout** (`/logout`) -> redirects to `/` with confirmation alert.
9. Log in on `/login` using the **Demo Administrator** credentials -> redirects to `/admin`.
10. Inspect the live metrics (total customers, vehicles, bookings, pending requests) on `/admin`.
11. Open **Manage Bookings** (`/admin/bookings`) and locate the pending request.
12. Click **Approve** -> verifies there is no overlapping Confirmed conflict and updates status to **Confirmed**.
13. Log out of the administrator account.
14. Log back in as the customer.
15. Open **My Bookings** (`/my-bookings`) and confirm the status now displays **Confirmed**.
