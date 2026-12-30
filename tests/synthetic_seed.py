"""Invented fixture, created mathematically. No personal historical data."""
def make_seed():
    def bucket(g,p,b):
        return dict(grid=g,pv=p,battery=b,unknown=0,cost=round((g+b)*.35+p*.07,8))
    def box(days):
        totals={k:round(sum(x[k] for x in days.values()),8) for k in bucket(0,0,0)}
        return dict(days=days,lifetime=totals,register_at_cutoff_kwh=sum(totals[k] for k in ('grid','pv','battery','unknown')))
    return dict(schema_version=1,kind="easee_bmw_historical_seed",seed_id="synthetic-seed-v1",
                timezone="Europe/Berlin",energy_unit="kWh",cost_currency="EUR",
                cutoff_utc="2020-12-27T21:30:00Z",
                boxes={"oben":box({"2020-08-03":bucket(10,30,20),"2020-12-27":bucket(40,0,0)}),
                       "unten":box({"2020-08-03":bucket(5,3,2),"2020-12-27":bucket(30,0,0)})},
                bridge={"rows":{"oben":[{"end":"2020-12-27T22:00:00Z","kwh":3.99},{"end":"2020-12-28T15:00:00Z","kwh":16.0}],"unten":[]}})
