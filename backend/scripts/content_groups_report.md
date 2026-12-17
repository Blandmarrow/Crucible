# Content balance: the measurement's report

Judged groupings: **count** (silhouette picks test2 k=8, warcraft k=2; sensible 4 to 12). Sheet 6a3f9bf6c6937449.

## Coverage

| Set | Dataset | Captioned only | Images | File missing | Stored | Computed | No vector | Tag captions | Prose captions | No caption |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| test2 | Anime-2000s | True | 804 | 0 | 804 | 0 | 0 | 5 | 799 | 0 |
| warcraft | Warcraft | True | 661 | 0 | 0 | 661 | 0 | 561 | 100 | 0 |
| anime-full | Anime-2000s | False | 10051 | 0 | 10051 | 0 | 0 | 5 | 799 | 9247 |

## The pass mark

| Set | Groups | Images one kind | Mixed | Unclear | Unclear share (max 20%) | Share one kind | Pass (>= 80%) |
|---|---:|---:|---:|---:|---:|---:|---|
| test2 | 6 | 804 | 0 | 0 | 0.0% | 100.0% | True |
| warcraft | 6 | 661 | 0 | 0 | 0.0% | 100.0% | True |

Names, pooled: right 6, partly 6, wrong 0, unnamed 0: 100.0% right or partly (pass at 67%): True.

The group calls above are kept for the record: "one kind" could not fail, so the odd-one-out test below decides the groups (the user's call of 2026-12-16).

## Odd one out

| Set | Rounds | Found | Share (chance 1 in 6) | Pass (>= 70%) |
|---|---:|---:|---:|---|
| test2 | 60 | 36 | 60.0% | False |
| warcraft | 60 | 45 | 75.0% | True |

Per group (weak under 50%):

| Set | Group | Size | Name | Found | Share | Weak |
|---|---:|---:|---|---:|---:|---|
| test2 | 1 | 193 | round, straight, face | 9 / 10 | 90.0% |  |
| test2 | 2 | 178 | fingers, hand, lower | 3 / 10 | 30.0% | weak |
| test2 | 3 | 151 | man, eyes, wears | 4 / 10 | 40.0% | weak |
| test2 | 4 | 106 | man, men, him | 4 / 10 | 40.0% | weak |
| test2 | 5 | 99 | young, blue, spiky | 9 / 10 | 90.0% |  |
| test2 | 6 | 77 | sky, rectangular, low | 7 / 10 | 70.0% |  |
| warcraft | 1 | 148 | solo male, default character underwear, 3d game model render | 5 / 10 | 50.0% |  |
| warcraft | 2 | 142 | solo female, 3d game model render, flat painted game texture | 9 / 10 | 90.0% |  |
| warcraft | 3 | 118 | male, slight low angle, digital painting | 8 / 10 | 80.0% |  |
| warcraft | 4 | 118 | female, digital illustration, one figure | 9 / 10 | 90.0% |  |
| warcraft | 5 | 89 | tauren, wide flat nose, bipedal | 7 / 10 | 70.0% |  |
| warcraft | 6 | 46 | flat, solo, troll | 7 / 10 | 70.0% |  |

**Verdict: fail** (odd one out per set, and the names pooled)

## Group sizes (the findings' threshold data)

| Set | Rule | k | Images | Largest share | Under 3%: groups / images | Under 5%: groups / images | Under 8%: groups / images |
|---|---|---:|---:|---:|---:|---:|---:|
| test2 | silhouette | 8 | 804 | 24.1% | 0 / 0 | 0 / 0 | 1 / 44 |
| test2 | count | 6 | 804 | 24.0% | 0 / 0 | 0 / 0 | 0 / 0 |
| warcraft | silhouette | 2 | 661 | 64.1% | 0 / 0 | 0 / 0 | 0 / 0 |
| warcraft | count | 6 | 661 | 22.4% | 0 / 0 | 0 / 0 | 1 / 46 |
| anime-full | silhouette | 2 | 10051 | 57.5% | 0 / 0 | 0 / 0 | 0 / 0 |
| anime-full | count | 12 | 10051 | 11.0% | 0 / 0 | 0 / 0 | 5 / 3304 |

## Timing

| Set | Vectors | Total s | k-means s | Silhouette s |
|---|---:|---:|---:|---:|
| test2 | 804 | 0.396 | 0.366 | 0.03 |
| warcraft | 661 | 0.311 | 0.288 | 0.023 |
| anime-full | 10051 | 2.603 | 2.402 | 0.191 |
| resampled | 20000 | 6.136 | 5.938 | 0.197 |
| resampled | 40000 | 6.205 | 6.021 | 0.183 |
