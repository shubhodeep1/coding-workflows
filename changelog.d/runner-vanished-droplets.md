<!-- changelog: fixed -->
- **The runner scaler replaces droplets that vanish after DigitalOcean accepts them.** A droplet missing from DigitalOcean's list for 60 seconds is now replaced at once, in the fallback region if one is set, instead of after 4 minutes in the same region. In one hour on 29 December, 34 of 435 droplets vanished this way.
