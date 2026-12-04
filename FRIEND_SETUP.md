# Friend Worker Setup (Run in Parallel Across 5–7 Laptops)

Each friend runs this script on their laptop. Every worker automatically **locks/claims a different postcode** from the central CRM so nobody scrapes duplicates.

## 1. Requirements
- Python 3.9+
- Google Chrome installed on Mac/Windows

## 2. One-Time Install
```bash
pip3 install -r requirements.txt
```
*(If Chrome is not installed in the default path, run `python3 -m playwright install chromium`.)*

## 3. Run Your Worker
Replace `YOUR_CRM_URL`, `YOUR_TEAM_KEY`, and `FRIEND_NAME` (and optionally pick a `--division` so each friend covers a different region):

```bash
python3 upazila_restaurant_scraper.py \
  --crm-url "https://YOUR_CRM_URL.vercel.app" \
  --api-key "YOUR_TEAM_KEY" \
  --worker-name "FRIEND_NAME" \
  --grid-mode postcode \
  --keywords "restaurant,biryani,cafe,fast food,sweet shop,bakery,general store,supermarket" \
  --limit 50 \
  --max-results 80 \
  --headless
```

### Suggested Division Split for 7 Friends
- **Person 1:** `--division Dhaka`
- **Person 2:** `--division Chattogram`
- **Person 3:** `--division Rajshahi`
- **Person 4:** `--division Khulna`
- **Person 5:** `--division Sylhet`
- **Person 6:** `--division Rangpur`
- **Person 7:** `--division Barishal` (then `--division Mymensingh`)
