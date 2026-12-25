#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <deque>
#include <limits>
#include <utility>
#include <vector>

extern "C" {

// Shared record layout for Ichimoku level/pivot objects (Flats, Tips).
struct LevelRecord {
    int32_t line_type;   // 0 = tenkan (blue), 1 = kijun (red), 2 = span_b (yellow), 3 = span_a (green)
    int32_t start_idx;   // bar index where the object begins
    int32_t end_idx;     // bar index where formation ends (same as start_idx for Tips)
    int32_t touch_idx;   // first bar strictly after formation where low <= price <= high (-1 if open)
    int32_t peak_idx;    // bar index of furthest price strictly after touch_idx up to 2nd touch
    int32_t run_len;     // formation length in bars (1 for Tips)
    int32_t mitigated;   // 1 if touched, 0 if still open/unmitigated
    int32_t is_long;     // 1 if approached from above (long bounce), 0 if from below (short bounce)
    double  price;       // exact level price (entry)
    double  pen_pct;     // penetration % past price on first touch bar
    double  max_r;       // max reward / risk ratio between touch_idx + 1 and 2nd touch
    double  sl_price;    // stop loss price (penetration extreme on touch_idx)
    double  tp_price;    // target price (max-R peak extreme)
};

// Record layout for Bermuda (untouched or later-touched Kumo cloud) objects.
struct BermudaRecord {
    int32_t start_idx;   // bar index where the cloud segment begins
    int32_t end_idx;     // bar index where the cloud segment ends
    int32_t touch_idx;   // first bar strictly after end_idx where price reaches [low, high] (-1 if open)
    int32_t mitigated;   // 1 if touched later, 0 if still untouched/open
    int32_t is_bullish;  // 1 if green cloud (Span A >= Span B), 0 if red cloud (Span A < Span B)
    int32_t cloud_len;   // number of bars in the cloud segment
    double  low_price;   // min(Span A, Span B) across the entire cloud segment
    double  high_price;  // max(Span A, Span B) across the entire cloud segment
};

// Sliding window Donchian midpoint: (max_high + min_low) / 2 in O(N) using monotonic deques.
static void compute_donchian_mid(
    const double* high,
    const double* low,
    int32_t n,
    int32_t period,
    int32_t displacement,
    std::vector<double>& out
) {
    out.assign(n + displacement, std::numeric_limits<double>::quiet_NaN());
    if (n <= 0 || period <= 0) return;

    std::deque<int32_t> dq_max;
    std::deque<int32_t> dq_min;

    for (int32_t i = 0; i < n; ++i) {
        while (!dq_max.empty() && high[dq_max.back()] <= high[i]) dq_max.pop_back();
        dq_max.push_back(i);
        if (dq_max.front() <= i - period) dq_max.pop_front();

        while (!dq_min.empty() && low[dq_min.back()] >= low[i]) dq_min.pop_back();
        dq_min.push_back(i);
        if (dq_min.front() <= i - period) dq_min.pop_front();

        if (i >= period - 1) {
            out[i + displacement] = (high[dq_max.front()] + low[dq_min.front()]) * 0.5;
        }
    }
}

// Segment tree over (low[i], high[i]) for O(log N) first-touch and min/max-with-index queries.
struct TouchSegTree {
    int32_t n = 0;
    int32_t size = 1;
    std::vector<double> min_low;
    std::vector<int32_t> min_idx;
    std::vector<double> max_high;
    std::vector<int32_t> max_idx;

    void build(const double* low, const double* high, int32_t count) {
        n = count;
        size = 1;
        while (size < n) size <<= 1;
        min_low.assign(2 * size, std::numeric_limits<double>::infinity());
        min_idx.assign(2 * size, -1);
        max_high.assign(2 * size, -std::numeric_limits<double>::infinity());
        max_idx.assign(2 * size, -1);

        for (int32_t i = 0; i < n; ++i) {
            min_low[size + i] = low[i];
            min_idx[size + i] = i;
            max_high[size + i] = high[i];
            max_idx[size + i] = i;
        }
        for (int32_t i = size - 1; i >= 1; --i) {
            int32_t l = i << 1;
            int32_t r = l | 1;
            if (min_low[l] <= min_low[r]) {
                min_low[i] = min_low[l];
                min_idx[i] = min_idx[l];
            } else {
                min_low[i] = min_low[r];
                min_idx[i] = min_idx[r];
            }
            if (max_high[l] >= max_high[r]) {
                max_high[i] = max_high[l];
                max_idx[i] = max_idx[l];
            } else {
                max_high[i] = max_high[r];
                max_idx[i] = max_idx[r];
            }
        }
    }

    int32_t find_first_overlap(
        int32_t node, int32_t nl, int32_t nr, int32_t ql, int32_t qr, double lo_p, double hi_p
    ) const {
        if (nr < ql || nl > qr) return -1;
        if (max_high[node] < lo_p || min_low[node] > hi_p) return -1;
        if (nl == nr) return nl;
        int32_t mid = (nl + nr) >> 1;
        int32_t left_res = find_first_overlap(node << 1, nl, mid, ql, qr, lo_p, hi_p);
        if (left_res != -1) return left_res;
        return find_first_overlap((node << 1) | 1, mid + 1, nr, ql, qr, lo_p, hi_p);
    }

    int32_t query_range(int32_t ql, int32_t qr, double lo_p, double hi_p) const {
        if (n <= 0 || ql >= n || qr < 0 || ql > qr) return -1;
        return find_first_overlap(1, 0, size - 1, std::max(0, ql), std::min(n - 1, qr), lo_p, hi_p);
    }

    std::pair<double, int32_t> query_max_high_with_idx(int32_t ql, int32_t qr) const {
        if (n <= 0 || ql >= n || qr < 0 || ql > qr) {
            return {-std::numeric_limits<double>::infinity(), -1};
        }
        int32_t l = std::max(0, ql) + size;
        int32_t r = std::min(n - 1, qr) + size;
        double best_v = -std::numeric_limits<double>::infinity();
        int32_t best_i = -1;
        while (l <= r) {
            if (l & 1) {
                if (max_high[l] > best_v) { best_v = max_high[l]; best_i = max_idx[l]; }
                ++l;
            }
            if (!(r & 1)) {
                if (max_high[r] > best_v) { best_v = max_high[r]; best_i = max_idx[r]; }
                --r;
            }
            l >>= 1;
            r >>= 1;
        }
        return {best_v, best_i};
    }

    std::pair<double, int32_t> query_min_low_with_idx(int32_t ql, int32_t qr) const {
        if (n <= 0 || ql >= n || qr < 0 || ql > qr) {
            return {std::numeric_limits<double>::infinity(), -1};
        }
        int32_t l = std::max(0, ql) + size;
        int32_t r = std::min(n - 1, qr) + size;
        double best_v = std::numeric_limits<double>::infinity();
        int32_t best_i = -1;
        while (l <= r) {
            if (l & 1) {
                if (min_low[l] < best_v) { best_v = min_low[l]; best_i = min_idx[l]; }
                ++l;
            }
            if (!(r & 1)) {
                if (min_low[r] < best_v) { best_v = min_low[r]; best_i = min_idx[r]; }
                --r;
            }
            l >>= 1;
            r >>= 1;
        }
        return {best_v, best_i};
    }
};

// Shared helper to populate touch, penetration %, and no-lookahead Max-R for any level.
static bool populate_level_metrics(
    const double* high,
    const double* low,
    int32_t bar_count,
    const TouchSegTree& seg,
    int32_t line_type,
    int32_t start_idx,
    int32_t end_idx,
    int32_t run_len,
    double val,
    double tol_rel,
    double max_pen_pct,
    double min_r,
    LevelRecord& rec
) {
    const double eps = 1e-12;
    if (!std::isfinite(val) || std::fabs(val) <= eps) return false;

    double r = std::max(0.0, tol_rel) * std::fabs(val);
    int32_t touch_start = end_idx + 1;
    int32_t touch_idx = -1;
    int32_t peak_idx = -1;
    int32_t is_long = 1;
    double pen_pct = 0.0;
    double max_r = 0.0;
    double sl_price = val;
    double tp_price = val;

    if (touch_start < bar_count) {
        touch_idx = seg.query_range(touch_start, bar_count - 1, val - r, val + r);
    }

    if (touch_idx != -1) {
        int32_t ref_idx = (touch_idx > 0) ? (touch_idx - 1) : touch_idx;
        double ref_mid = (high[ref_idx] + low[ref_idx]) * 0.5;
        bool from_above = (ref_mid >= val);
        is_long = from_above ? 1 : 0;

        double depth = from_above ? (val - low[touch_idx]) : (high[touch_idx] - val);
        if (depth < 0.0) depth = 0.0;
        pen_pct = (depth / val) * 100.0;

        if (max_pen_pct >= 0.0 && pen_pct > max_pen_pct) return false;

        // Scan strictly AFTER touch_idx to eliminate intra-candle lookahead bias.
        int32_t touch2_idx = -1;
        if (touch_idx + 1 < bar_count) {
            touch2_idx = seg.query_range(touch_idx + 1, bar_count - 1, val - r, val + r);
        }
        int32_t range_start = touch_idx + 1;
        int32_t range_end = (touch2_idx != -1) ? touch2_idx : (bar_count - 1);

        double min_valid_risk = std::fabs(val) * 1e-6;
        if (depth > min_valid_risk && range_start <= range_end) {
            double risk = depth;
            double reward = 0.0;

            if (from_above) {
                sl_price = val - risk;
                auto [max_fav, max_i] = seg.query_max_high_with_idx(range_start, range_end);
                if (std::isfinite(max_fav) && max_fav > val) {
                    reward = max_fav - val;
                    tp_price = max_fav;
                    peak_idx = max_i;
                } else {
                    tp_price = val;
                    peak_idx = touch_idx;
                }
            } else {
                sl_price = val + risk;
                auto [min_fav, min_i] = seg.query_min_low_with_idx(range_start, range_end);
                if (std::isfinite(min_fav) && min_fav < val) {
                    reward = val - min_fav;
                    tp_price = min_fav;
                    peak_idx = min_i;
                } else {
                    tp_price = val;
                    peak_idx = touch_idx;
                }
            }
            max_r = reward / risk;
        }

        if (min_r > 0.0 && max_r < min_r) return false;
    }

    rec.line_type = line_type;
    rec.start_idx = start_idx;
    rec.end_idx = end_idx;
    rec.touch_idx = touch_idx;
    rec.peak_idx = peak_idx;
    rec.run_len = run_len;
    rec.mitigated = (touch_idx != -1) ? 1 : 0;
    rec.is_long = is_long;
    rec.price = val;
    rec.pen_pct = pen_pct;
    rec.max_r = max_r;
    rec.sl_price = sl_price;
    rec.tp_price = tp_price;
    return true;
}

// Compute Kumo cloud segments split by cloud color switches (Span A >= Span B vs < Span B).
struct CloudSegment {
    int32_t start;
    int32_t end;
};

static std::vector<CloudSegment> build_cloud_segments(
    const std::vector<double>& span_a,
    const std::vector<double>& span_b
) {
    std::vector<CloudSegment> clouds;
    const int32_t m = static_cast<int32_t>(std::min(span_a.size(), span_b.size()));
    int32_t cur_start = -1;
    int32_t cur_sign = 0;

    for (int32_t i = 0; i < m; ++i) {
        if (!std::isfinite(span_a[i]) || !std::isfinite(span_b[i])) {
            if (cur_start != -1) {
                clouds.push_back({cur_start, i - 1});
                cur_start = -1;
                cur_sign = 0;
            }
            continue;
        }
        int32_t s = (span_a[i] >= span_b[i]) ? 1 : -1;
        if (cur_start == -1) {
            cur_start = i;
            cur_sign = s;
        } else if (s != cur_sign) {
            clouds.push_back({cur_start, i - 1});
            cur_start = i;
            cur_sign = s;
        }
    }
    if (cur_start != -1) {
        clouds.push_back({cur_start, m - 1});
    }
    return clouds;
}

static void extract_flats_for_line(
    const double* high,
    const double* low,
    const std::vector<double>& line,
    int32_t line_type,
    int32_t min_len,
    double tol_rel,
    double max_pen_pct,
    double min_r,
    const TouchSegTree& seg,
    int32_t bar_count,
    LevelRecord* out_buf,
    int32_t max_out,
    int32_t& out_count
) {
    const int32_t m = static_cast<int32_t>(line.size());
    const double eps = 1e-12;
    int32_t i = 0;

    while (i < m) {
        if (!std::isfinite(line[i])) {
            ++i;
            continue;
        }
        double val = line[i];
        int32_t j = i + 1;
        while (j < m && std::isfinite(line[j]) && std::fabs(line[j] - val) <= eps * std::max(1.0, std::fabs(val))) {
            ++j;
        }
        int32_t run_len = j - i;
        if (run_len >= min_len && out_count < max_out) {
            int32_t end_idx = j - 1;
            // Discard flat if price crosses it directly during its formation.
            if (i < bar_count) {
                int32_t check_end = std::min(end_idx, bar_count - 1);
                if (seg.query_range(i, check_end, val, val) != -1) {
                    i = j;
                    continue;
                }
            }
            LevelRecord rec;
            if (populate_level_metrics(
                    high, low, bar_count, seg, line_type, i, end_idx, run_len,
                    val, tol_rel, max_pen_pct, min_r, rec)) {
                out_buf[out_count++] = rec;
            }
        }
        i = j;
    }
}

// line_mask: bit 0 (1) = tenkan (blue), bit 1 (2) = kijun (red), bit 2 (4) = span_b (yellow)
int32_t compute_ichimoku_flats(
    const double* high,
    const double* low,
    int32_t n,
    int32_t tenkan_p,
    int32_t kijun_p,
    int32_t span_b_p,
    int32_t displacement,
    int32_t line_mask,
    int32_t min_len,
    double tol_rel,
    double max_pen_pct,
    double min_r,
    LevelRecord* out_buf,
    int32_t max_out
) {
    if (!high || !low || n <= 0 || !out_buf || max_out <= 0) return 0;
    if (min_len < 1) min_len = 1;
    if (tol_rel < 0.0) tol_rel = 0.0;

    TouchSegTree seg;
    seg.build(low, high, n);

    int32_t out_count = 0;

    if (line_mask & 1) {
        std::vector<double> tenkan;
        compute_donchian_mid(high, low, n, tenkan_p, 0, tenkan);
        extract_flats_for_line(high, low, tenkan, 0, min_len, tol_rel, max_pen_pct, min_r, seg, n, out_buf, max_out, out_count);
    }
    if (line_mask & 2) {
        std::vector<double> kijun;
        compute_donchian_mid(high, low, n, kijun_p, 0, kijun);
        extract_flats_for_line(high, low, kijun, 1, min_len, tol_rel, max_pen_pct, min_r, seg, n, out_buf, max_out, out_count);
    }
    if (line_mask & 4) {
        std::vector<double> span_b;
        compute_donchian_mid(high, low, n, span_b_p, displacement, span_b);
        extract_flats_for_line(high, low, span_b, 2, min_len, tol_rel, max_pen_pct, min_r, seg, n, out_buf, max_out, out_count);
    }

    return out_count;
}

// Absolute interior cloud-switch Tips (max & min strictly inside each Kumo cloud segment).
// line_mask:
//   bit 0 (1) = tenkan (blue)
//   bit 1 (2) = kijun  (red)
//   bit 2 (4) = span_b (yellow)
//   bit 3 (8) = span_a (green cloud edge)
int32_t compute_ichimoku_tips(
    const double* high,
    const double* low,
    int32_t n,
    int32_t tenkan_p,
    int32_t kijun_p,
    int32_t span_b_p,
    int32_t displacement,
    int32_t line_mask,
    double max_pen_pct,
    double min_r,
    LevelRecord* out_buf,
    int32_t max_out
) {
    if (!high || !low || n <= 0 || !out_buf || max_out <= 0) return 0;

    std::vector<double> tenkan, kijun, span_b;
    compute_donchian_mid(high, low, n, tenkan_p, 0, tenkan);
    compute_donchian_mid(high, low, n, kijun_p, 0, kijun);
    compute_donchian_mid(high, low, n, span_b_p, displacement, span_b);

    const int32_t m = n + displacement;
    std::vector<double> span_a(m, std::numeric_limits<double>::quiet_NaN());
    for (int32_t i = 0; i < n; ++i) {
        if (std::isfinite(tenkan[i]) && std::isfinite(kijun[i])) {
            span_a[i + displacement] = (tenkan[i] + kijun[i]) * 0.5;
        }
    }

    const auto clouds = build_cloud_segments(span_a, span_b);
    TouchSegTree seg;
    seg.build(low, high, n);

    const double eps = 1e-12;
    int32_t out_count = 0;

    auto emit_tip = [&](int32_t line_type, int32_t tip_idx, double val) {
        if (out_count >= max_out || !std::isfinite(val) || std::fabs(val) <= eps) return;
        if (out_count > 0) {
            const auto& prev = out_buf[out_count - 1];
            if (prev.line_type == line_type &&
                std::fabs(prev.price - val) <= eps * std::max(1.0, std::fabs(val))) {
                return;
            }
        }
        LevelRecord rec;
        if (populate_level_metrics(
                high, low, n, seg, line_type, tip_idx, tip_idx, 1,
                val, 0.0, max_pen_pct, min_r, rec)) {
            out_buf[out_count++] = rec;
        }
    };

    if (line_mask & (4 | 8)) {
        for (const auto& c : clouds) {
            int32_t s = std::max(0, c.start);
            int32_t e = std::min(c.end, m - 1);
            if (e - s < 2) continue;

            double max_v = -std::numeric_limits<double>::infinity();
            int32_t max_i = -1, max_line = -1;
            double min_v = std::numeric_limits<double>::infinity();
            int32_t min_i = -1, min_line = -1;

            for (int32_t k = s; k <= e; ++k) {
                if (std::isfinite(span_a[k])) {
                    if (span_a[k] > max_v) { max_v = span_a[k]; max_i = k; max_line = 3; }
                    if (span_a[k] < min_v) { min_v = span_a[k]; min_i = k; min_line = 3; }
                }
                if (std::isfinite(span_b[k])) {
                    if (span_b[k] > max_v) { max_v = span_b[k]; max_i = k; max_line = 2; }
                    if (span_b[k] < min_v) { min_v = span_b[k]; min_i = k; min_line = 2; }
                }
            }
            if (max_i > s && max_i < e && (line_mask & (max_line == 2 ? 4 : 8))) {
                emit_tip(max_line, max_i, max_v);
            }
            if (min_i > s && min_i < e && min_i != max_i && (line_mask & (min_line == 2 ? 4 : 8))) {
                emit_tip(min_line, min_i, min_v);
            }
        }
    }

    auto process_interior_line = [&](const std::vector<double>& line, int32_t line_type) {
        const int32_t lm = static_cast<int32_t>(line.size());
        for (const auto& c : clouds) {
            int32_t s = std::max(0, c.start);
            int32_t e = std::min(c.end, lm - 1);
            if (e - s < 2) continue;

            double max_v = -std::numeric_limits<double>::infinity();
            double min_v = std::numeric_limits<double>::infinity();
            int32_t max_i = -1, min_i = -1;

            for (int32_t k = s; k <= e; ++k) {
                double v = line[k];
                if (!std::isfinite(v)) continue;
                if (v > max_v) { max_v = v; max_i = k; }
                if (v < min_v) { min_v = v; min_i = k; }
            }
            if (max_i > s && max_i < e) emit_tip(line_type, max_i, max_v);
            if (min_i > s && min_i < e && min_i != max_i) emit_tip(line_type, min_i, min_v);
        }
    };

    if (line_mask & 1) process_interior_line(tenkan, 0);
    if (line_mask & 2) process_interior_line(kijun, 1);

    return out_count;
}

// Compute Bermuda zones: finished Kumo cloud segments (end_idx < n) that price did NOT touch
// during their formation [start_idx, end_idx]. When include_touched != 0, zones that were
// later touched after end_idx are also emitted with touch_idx set to the first meeting bar.
int32_t compute_ichimoku_bermudas(
    const double* high,
    const double* low,
    int32_t n,
    int32_t tenkan_p,
    int32_t kijun_p,
    int32_t span_b_p,
    int32_t displacement,
    int32_t include_touched,
    BermudaRecord* out_buf,
    int32_t max_out
) {
    if (!high || !low || n <= 0 || !out_buf || max_out <= 0) return 0;

    std::vector<double> tenkan, kijun, span_b;
    compute_donchian_mid(high, low, n, tenkan_p, 0, tenkan);
    compute_donchian_mid(high, low, n, kijun_p, 0, kijun);
    compute_donchian_mid(high, low, n, span_b_p, displacement, span_b);

    const int32_t m = n + displacement;
    std::vector<double> span_a(m, std::numeric_limits<double>::quiet_NaN());
    for (int32_t i = 0; i < n; ++i) {
        if (std::isfinite(tenkan[i]) && std::isfinite(kijun[i])) {
            span_a[i + displacement] = (tenkan[i] + kijun[i]) * 0.5;
        }
    }

    const auto clouds = build_cloud_segments(span_a, span_b);
    TouchSegTree seg;
    seg.build(low, high, n);

    int32_t out_count = 0;
    for (const auto& c : clouds) {
        if (out_count >= max_out) break;
        // Only consider completely finished cloud segments (end_idx < n, so the cloud
        // has fully passed and flipped color before the latest candle).
        if (c.end >= n) continue;

        double cloud_lo = std::numeric_limits<double>::infinity();
        double cloud_hi = -std::numeric_limits<double>::infinity();
        for (int32_t k = c.start; k <= c.end; ++k) {
            double a = span_a[k];
            double b = span_b[k];
            if (a < cloud_lo) cloud_lo = a;
            if (b < cloud_lo) cloud_lo = b;
            if (a > cloud_hi) cloud_hi = a;
            if (b > cloud_hi) cloud_hi = b;
        }
        if (!std::isfinite(cloud_lo) || !std::isfinite(cloud_hi) || cloud_hi < cloud_lo) continue;

        // Must be untouched during its own formation [c.start, c.end] to qualify as a Bermuda.
        if (seg.query_range(c.start, c.end, cloud_lo, cloud_hi) != -1) continue;

        int32_t touch_idx = -1;
        if (c.end + 1 < n) {
            touch_idx = seg.query_range(c.end + 1, n - 1, cloud_lo, cloud_hi);
        }
        if (touch_idx != -1 && !include_touched) continue;

        BermudaRecord rec;
        rec.start_idx = c.start;
        rec.end_idx = c.end;
        rec.touch_idx = touch_idx;
        rec.mitigated = (touch_idx != -1) ? 1 : 0;
        rec.is_bullish = (span_a[c.start] >= span_b[c.start]) ? 1 : 0;
        rec.cloud_len = c.end - c.start + 1;
        rec.low_price = cloud_lo;
        rec.high_price = cloud_hi;
        out_buf[out_count++] = rec;
    }
    return out_count;
}

// Record layout for Phase 1 ATR-normalized event study (no survivorship bias).
struct EventRecord {
    int32_t obj_kind;            // 0 = flat, 1 = tip, 2 = bermuda_edge
    int32_t line_type;           // 0 = tenkan, 1 = kijun, 2 = span_b, 3 = span_a, 4 = bermuda_edge
    int32_t start_idx;           // object formation start index
    int32_t end_idx;             // object formation end index
    int32_t approach_idx;        // first bar strictly after end_idx entering [price - tol*ATR, price + tol*ATR]
    int32_t exact_touch_idx;     // first bar strictly after end_idx with low <= price <= high (-1 if never)
    int32_t run_len;             // formation length in bars (1 for tips, cloud_len for bermudas)
    int32_t flat_ord_in_cloud;   // 1-based ordinal index of this flat inside its Kumo cloud segment (0 if N/A)
    int32_t cloud_bullish;       // 1 if green cloud (Span A >= Span B), 0 if red
    int32_t approached;          // 1 if entered approach zone, 0 if still open
    int32_t exact_touched;       // 1 if exact price touched within horizon, 0 otherwise (incl. near-miss)
    int32_t is_long;             // 1 if approached from above (long bounce), 0 if from below (short bounce)
    int32_t is_censored;         // 1 if fewer than horizon_bars exist after approach_idx
    int32_t kumo_state;          // +1 above cloud, 0 inside, -1 below at approach_idx - 1
    int32_t age_bars;            // approach_idx - end_idx (or bar_count - 1 - end_idx if unapproached)
    int32_t horizon_end_idx;     // min(bar_count - 1, approach_idx + horizon_bars)
    double  price;               // level price
    double  zone_other_edge;     // for bermudas: opposite cloud edge price; else same as price
    double  atr_ref;             // Wilder ATR(14) at approach_idx - 1 (or last bar if open)
    double  atr_pct;             // atr_ref / price * 100
    double  atr_regime_pct;      // percentile rank [0..1] of ATR/close over trailing 100 bars
    double  cloud_area_atr;      // sum |span_a - span_b| over [start..end] / (atr_end * max(1, run_len))
    double  cloud_signed_atr;    // mean signed (level - cloud_mid) / atr_end over formation
    double  dist_to_kumo_atr;    // signed distance from level to nearest cloud edge at approach_idx - 1
    double  max_dist_before_atr; // max favorable distance from level before approach_idx (in atr_ref)
    double  approach_vel_3_atr;  // 3-bar velocity oriented toward level (positive = sprinting in)
    double  approach_vel_10_atr; // 10-bar velocity oriented toward level
    double  mae_touch_bar_atr;   // adverse excursion on approach bar (negative = near-miss!)
    double  mae_atr;             // worst adverse excursion over [approach_idx..horizon_end] (signed, ATR units)
    double  mfe_atr;             // best favorable excursion over [approach_idx+1..horizon_end] (ATR units)
    double  mfe_short_atr;       // best favorable excursion over [approach_idx+1..min(horizon_end, approach_idx+20)]
    double  pen_pct;             // raw % penetration on approach bar (0 if near-miss)
    double  barrier_hit_1atr;    // +1/+2/+3 if hit +k*ATR before -1.0*ATR, -1 if stopped, 0 if neither (OHLC est)
    double  barrier_hit_15atr;   // same with SL = 1.5*ATR
};

// Wilder ATR(period), causal: atr[i] uses bars 0..i only.
static void compute_atr(
    const double* high,
    const double* low,
    const double* close,
    int32_t n,
    int32_t period,
    std::vector<double>& atr
) {
    atr.assign(n, std::numeric_limits<double>::quiet_NaN());
    if (n <= 0 || period <= 0) return;

    std::vector<double> tr(n, 0.0);
    tr[0] = std::max(0.0, high[0] - low[0]);
    for (int32_t i = 1; i < n; ++i) {
        double hl = high[i] - low[i];
        double hc = std::fabs(high[i] - close[i - 1]);
        double lc = std::fabs(low[i] - close[i - 1]);
        tr[i] = std::max({hl, hc, lc});
    }

    if (n < period) {
        double sum = 0.0;
        for (int32_t i = 0; i < n; ++i) {
            sum += tr[i];
            atr[i] = sum / static_cast<double>(i + 1);
        }
        return;
    }

    double sum = 0.0;
    for (int32_t i = 0; i < period; ++i) {
        sum += tr[i];
        atr[i] = sum / static_cast<double>(i + 1);
    }
    double prev = sum / static_cast<double>(period);
    atr[period - 1] = prev;
    for (int32_t i = period; i < n; ++i) {
        prev = (prev * (period - 1) + tr[i]) / static_cast<double>(period);
        atr[i] = prev;
    }
}

// Compute percentile rank of x[idx] over trailing [max(0, idx - win + 1) .. idx].
static double trailing_percentile(const std::vector<double>& x, int32_t idx, int32_t win) {
    if (idx < 0 || idx >= static_cast<int32_t>(x.size())) return 0.5;
    double cur = x[idx];
    if (!std::isfinite(cur)) return 0.5;
    int32_t start = std::max(0, idx - win + 1);
    int32_t total = 0;
    int32_t leq = 0;
    for (int32_t i = start; i <= idx; ++i) {
        if (std::isfinite(x[i])) {
            ++total;
            if (x[i] <= cur) ++leq;
        }
    }
    return total > 0 ? static_cast<double>(leq) / static_cast<double>(total) : 0.5;
}

// Simple conservative OHLC barrier simulator (SL checked BEFORE TP inside same bar).
// Returns: highest R hit before SL (e.g. 2.0, 1.0, or 3.0), -1.0 if SL hit first, 0.0 if timed out.
static double sim_ohlc_barrier(
    const double* high,
    const double* low,
    int32_t start_bar,
    int32_t end_bar,
    double entry,
    bool is_long,
    double sl_dist,
    double target_r
) {
    if (sl_dist <= 1e-12 || start_bar > end_bar) return 0.0;
    double sl = is_long ? (entry - sl_dist) : (entry + sl_dist);
    double tp = is_long ? (entry + target_r * sl_dist) : (entry - target_r * sl_dist);
    for (int32_t i = start_bar; i <= end_bar; ++i) {
        bool hit_sl = is_long ? (low[i] <= sl) : (high[i] >= sl);
        bool hit_tp = is_long ? (high[i] >= tp) : (low[i] <= tp);
        if (hit_sl) return -1.0; // conservative tie-break
        if (hit_tp) return target_r;
    }
    return 0.0;
}

// Find first bar i in [ql, qr] where price enters [val - tol_atr * atr[i-1], val + tol_atr * atr[i-1]].
// Uses causal atr[i-1] (falls back to atr[i] only if i == 0).
static int32_t find_first_atr_approach(
    const double* high,
    const double* low,
    const std::vector<double>& atr,
    int32_t n,
    int32_t ql,
    int32_t qr,
    double val,
    double tol_atr,
    const TouchSegTree& seg
) {
    if (n <= 0 || ql >= n || qr < ql) return -1;
    ql = std::max(0, ql);
    qr = std::min(n - 1, qr);
    // Fast path: if tol_atr == 0, segment tree exact query.
    if (tol_atr <= 0.0) {
        return seg.query_range(ql, qr, val, val);
    }
    // Check max possible tolerance via coarse jump: scan forward (still super fast in C++ for N<=500k).
    // Note: levels are usually approached within hundreds/thousands of bars; use block skip using max ATR.
    for (int32_t i = ql; i <= qr; ++i) {
        double a = (i > 0) ? atr[i - 1] : atr[i];
        if (!std::isfinite(a) || a <= 0.0) a = std::fabs(val) * 0.005;
        double pad = tol_atr * a;
        if (high[i] >= val - pad && low[i] <= val + pad) {
            return i;
        }
    }
    return -1;
}

// Populate a full Phase 1 EventRecord with zero survivorship bias and causal ATR normalization.
static bool populate_event_record(
    const double* high,
    const double* low,
    const double* close,
    const std::vector<double>& atr,
    const std::vector<double>& atr_pct_series,
    const std::vector<double>& span_a,
    const std::vector<double>& span_b,
    const std::vector<int32_t>& bar_cloud_idx,
    int32_t n,
    const TouchSegTree& seg,
    int32_t obj_kind,
    int32_t line_type,
    int32_t start_idx,
    int32_t end_idx,
    int32_t run_len,
    int32_t flat_ord_in_cloud,
    double val,
    double zone_other_edge,
    double tol_atr,
    int32_t horizon_bars,
    EventRecord& rec
) {
    const double eps = 1e-12;
    if (!std::isfinite(val) || std::fabs(val) <= eps) return false;
    if (start_idx < 0 || end_idx < start_idx) return false;

    int32_t m_cloud = static_cast<int32_t>(std::min(span_a.size(), span_b.size()));

    // Formation cloud features (strictly computed over [start_idx .. end_idx]).
    int32_t ref_end = std::min(end_idx, n - 1);
    double atr_end = (ref_end >= 0 && std::isfinite(atr[ref_end]) && atr[ref_end] > eps)
        ? atr[ref_end] : std::fabs(val) * 0.01;

    double area_sum = 0.0;
    double signed_sum = 0.0;
    int32_t cloud_cnt = 0;
    int32_t bull_votes = 0;
    for (int32_t k = start_idx; k <= end_idx && k < m_cloud; ++k) {
        if (std::isfinite(span_a[k]) && std::isfinite(span_b[k])) {
            double diff = span_a[k] - span_b[k];
            area_sum += std::fabs(diff);
            double mid = (span_a[k] + span_b[k]) * 0.5;
            signed_sum += (val - mid);
            if (diff >= 0.0) ++bull_votes;
            ++cloud_cnt;
        }
    }
    double cloud_area_atr = (cloud_cnt > 0) ? (area_sum / (atr_end * static_cast<double>(cloud_cnt))) : 0.0;
    double cloud_signed_atr = (cloud_cnt > 0) ? (signed_sum / (atr_end * static_cast<double>(cloud_cnt))) : 0.0;
    int32_t cloud_bullish = (cloud_cnt > 0 && bull_votes * 2 >= cloud_cnt) ? 1 : 0;

    int32_t approach_start = end_idx + 1;
    int32_t approach_idx = -1;
    if (approach_start < n) {
        approach_idx = find_first_atr_approach(high, low, atr, n, approach_start, n - 1, val, tol_atr, seg);
    }

    std::memset(&rec, 0, sizeof(EventRecord));
    rec.obj_kind = obj_kind;
    rec.line_type = line_type;
    rec.start_idx = start_idx;
    rec.end_idx = end_idx;
    rec.approach_idx = approach_idx;
    rec.exact_touch_idx = -1;
    rec.run_len = run_len;
    rec.flat_ord_in_cloud = flat_ord_in_cloud;
    rec.cloud_bullish = cloud_bullish;
    rec.price = val;
    rec.zone_other_edge = zone_other_edge;
    rec.cloud_area_atr = cloud_area_atr;
    rec.cloud_signed_atr = cloud_signed_atr;

    if (approach_idx == -1) {
        int32_t last_i = n - 1;
        double a_last = (last_i >= 0 && std::isfinite(atr[last_i]) && atr[last_i] > eps)
            ? atr[last_i] : std::fabs(val) * 0.01;
        rec.approached = 0;
        rec.exact_touched = 0;
        rec.is_long = (close[last_i] >= val) ? 1 : 0;
        rec.is_censored = 1;
        rec.age_bars = std::max(0, last_i - end_idx);
        rec.horizon_end_idx = last_i;
        rec.atr_ref = a_last;
        rec.atr_pct = (a_last / val) * 100.0;
        rec.atr_regime_pct = trailing_percentile(atr_pct_series, last_i, 100);
        return true;
    }

    int32_t ref_i = (approach_idx > 0) ? (approach_idx - 1) : approach_idx;
    double atr_ref = (std::isfinite(atr[ref_i]) && atr[ref_i] > eps) ? atr[ref_i] : std::fabs(val) * 0.01;
    bool is_long = (close[ref_i] >= val);

    int32_t h_end = std::min(n - 1, approach_idx + std::max(1, horizon_bars));
    int32_t is_censored = (approach_idx + horizon_bars >= n) ? 1 : 0;

    // Exact touch check within [approach_idx .. h_end]
    int32_t exact_idx = seg.query_range(approach_idx, h_end, val, val);
    int32_t exact_touched = (exact_idx != -1) ? 1 : 0;

    // Max favorable distance traveled away from level between end_idx+1 and approach_idx-1.
    double max_dist_before_atr = 0.0;
    if (approach_start <= ref_i) {
        if (is_long) {
            auto [mx, _] = seg.query_max_high_with_idx(approach_start, ref_i);
            if (std::isfinite(mx)) max_dist_before_atr = std::max(0.0, (mx - val) / atr_ref);
        } else {
            auto [mn, _] = seg.query_min_low_with_idx(approach_start, ref_i);
            if (std::isfinite(mn)) max_dist_before_atr = std::max(0.0, (val - mn) / atr_ref);
        }
    }

    // Approach velocity oriented toward the level (positive = moving fast into the level).
    double vel3 = 0.0;
    if (ref_i >= 3) {
        double move = close[ref_i] - close[ref_i - 3];
        vel3 = (is_long ? -move : move) / atr_ref;
    }
    double vel10 = 0.0;
    if (ref_i >= 10) {
        double move = close[ref_i] - close[ref_i - 10];
        vel10 = (is_long ? -move : move) / atr_ref;
    }

    // Kumo state at ref_i (causal).
    int32_t kumo_state = 0;
    double dist_to_kumo_atr = 0.0;
    if (ref_i < m_cloud && std::isfinite(span_a[ref_i]) && std::isfinite(span_b[ref_i])) {
        double k_hi = std::max(span_a[ref_i], span_b[ref_i]);
        double k_lo = std::min(span_a[ref_i], span_b[ref_i]);
        if (close[ref_i] > k_hi) {
            kumo_state = 1;
            dist_to_kumo_atr = (val - k_hi) / atr_ref;
        } else if (close[ref_i] < k_lo) {
            kumo_state = -1;
            dist_to_kumo_atr = (k_lo - val) / atr_ref;
        } else {
            kumo_state = 0;
            dist_to_kumo_atr = 0.0;
        }
    }

    // Signed adverse excursion on approach bar (NEGATIVE = stopped short / near-miss!).
    double touch_depth = is_long ? (val - low[approach_idx]) : (high[approach_idx] - val);
    double mae_touch_bar_atr = touch_depth / atr_ref;
    double pen_pct = (touch_depth > 0.0) ? (touch_depth / val) * 100.0 : 0.0;

    // Worst adverse excursion across [approach_idx .. h_end] in ATR units.
    double mae_full = touch_depth;
    if (is_long) {
        auto [mn, _] = seg.query_min_low_with_idx(approach_idx, h_end);
        if (std::isfinite(mn)) mae_full = val - mn;
    } else {
        auto [mx, _] = seg.query_max_high_with_idx(approach_idx, h_end);
        if (std::isfinite(mx)) mae_full = mx - val;
    }
    double mae_atr = mae_full / atr_ref;

    // Best favorable excursion strictly AFTER approach_idx to avoid intra-candle lookahead.
    double mfe_atr = 0.0;
    double mfe_short_atr = 0.0;
    int32_t mfe_start = approach_idx + 1;
    if (mfe_start <= h_end) {
        if (is_long) {
            auto [mx, _] = seg.query_max_high_with_idx(mfe_start, h_end);
            if (std::isfinite(mx)) mfe_atr = std::max(0.0, (mx - val) / atr_ref);
            int32_t s_end = std::min(h_end, approach_idx + 20);
            auto [mxs, _s] = seg.query_max_high_with_idx(mfe_start, s_end);
            if (std::isfinite(mxs)) mfe_short_atr = std::max(0.0, (mxs - val) / atr_ref);
        } else {
            auto [mn, _] = seg.query_min_low_with_idx(mfe_start, h_end);
            if (std::isfinite(mn)) mfe_atr = std::max(0.0, (val - mn) / atr_ref);
            int32_t s_end = std::min(h_end, approach_idx + 20);
            auto [mns, _s] = seg.query_min_low_with_idx(mfe_start, s_end);
            if (std::isfinite(mns)) mfe_short_atr = std::max(0.0, (val - mns) / atr_ref);
        }
    }

    // OHLC conservative barrier checks (realistic fill price — NO free distance on near-misses!).
    double sim_entry = (exact_idx == approach_idx) ? val : close[approach_idx];
    double b1 = sim_ohlc_barrier(high, low, mfe_start, h_end, sim_entry, is_long, 1.0 * atr_ref, 2.0);
    double b15 = sim_ohlc_barrier(high, low, mfe_start, h_end, sim_entry, is_long, 1.5 * atr_ref, 2.0);

    (void)bar_cloud_idx;
    rec.approached = 1;
    rec.exact_touched = exact_touched;
    rec.exact_touch_idx = exact_idx;
    rec.is_long = is_long ? 1 : 0;
    rec.is_censored = is_censored;
    rec.kumo_state = kumo_state;
    rec.age_bars = std::max(0, approach_idx - end_idx);
    rec.horizon_end_idx = h_end;
    rec.atr_ref = atr_ref;
    rec.atr_pct = (atr_ref / val) * 100.0;
    rec.atr_regime_pct = trailing_percentile(atr_pct_series, ref_i, 100);
    rec.dist_to_kumo_atr = dist_to_kumo_atr;
    rec.max_dist_before_atr = max_dist_before_atr;
    rec.approach_vel_3_atr = vel3;
    rec.approach_vel_10_atr = vel10;
    rec.mae_touch_bar_atr = mae_touch_bar_atr;
    rec.mae_atr = mae_atr;
    rec.mfe_atr = mfe_atr;
    rec.mfe_short_atr = mfe_short_atr;
    rec.pen_pct = pen_pct;
    rec.barrier_hit_1atr = b1;
    rec.barrier_hit_15atr = b15;
    return true;
}

// Compute full Phase 1 event table (Flats + Tips + Bermudas) with zero survivorship bias.
// include_mask: bit 0 (1) = flats, bit 1 (2) = tips, bit 2 (4) = bermudas
int32_t compute_ichimoku_events(
    const double* high,
    const double* low,
    const double* close,
    int32_t n,
    int32_t tenkan_p,
    int32_t kijun_p,
    int32_t span_b_p,
    int32_t displacement,
    int32_t include_mask,
    int32_t line_mask,
    int32_t min_flat_len,
    int32_t atr_period,
    double tol_atr,
    int32_t horizon_bars,
    EventRecord* out_buf,
    int32_t max_out
) {
    if (!high || !low || !close || n <= 0 || !out_buf || max_out <= 0) return 0;
    if (min_flat_len < 2) min_flat_len = 2;
    if (atr_period < 1) atr_period = 14;
    if (tol_atr < 0.0) tol_atr = 0.0;
    if (horizon_bars < 1) horizon_bars = 100;

    std::vector<double> tenkan, kijun, span_b;
    compute_donchian_mid(high, low, n, tenkan_p, 0, tenkan);
    compute_donchian_mid(high, low, n, kijun_p, 0, kijun);
    compute_donchian_mid(high, low, n, span_b_p, displacement, span_b);

    const int32_t m = n + displacement;
    std::vector<double> span_a(m, std::numeric_limits<double>::quiet_NaN());
    for (int32_t i = 0; i < n; ++i) {
        if (std::isfinite(tenkan[i]) && std::isfinite(kijun[i])) {
            span_a[i + displacement] = (tenkan[i] + kijun[i]) * 0.5;
        }
    }

    const auto clouds = build_cloud_segments(span_a, span_b);
    std::vector<int32_t> bar_cloud_idx(m, -1);
    for (int32_t ci = 0; ci < static_cast<int32_t>(clouds.size()); ++ci) {
        for (int32_t k = clouds[ci].start; k <= clouds[ci].end && k < m; ++k) {
            bar_cloud_idx[k] = ci;
        }
    }

    std::vector<double> atr;
    compute_atr(high, low, close, n, atr_period, atr);
    std::vector<double> atr_pct_series(n, 0.0);
    for (int32_t i = 0; i < n; ++i) {
        if (std::isfinite(atr[i]) && std::fabs(close[i]) > 1e-12) {
            atr_pct_series[i] = (atr[i] / std::fabs(close[i])) * 100.0;
        }
    }

    TouchSegTree seg;
    seg.build(low, high, n);

    const double eps = 1e-12;
    int32_t out_count = 0;

    // 1. Flats (with ordinal index inside Kumo cloud segment).
    if (include_mask & 1) {
        auto process_line_flats = [&](const std::vector<double>& line, int32_t line_type) {
            const int32_t lm = static_cast<int32_t>(line.size());
            std::vector<int32_t> cloud_flat_counter(clouds.size(), 0);
            int32_t i = 0;
            while (i < lm && out_count < max_out) {
                if (!std::isfinite(line[i])) { ++i; continue; }
                double val = line[i];
                int32_t j = i + 1;
                while (j < lm && std::isfinite(line[j]) && std::fabs(line[j] - val) <= eps * std::max(1.0, std::fabs(val))) {
                    ++j;
                }
                int32_t run_len = j - i;
                if (run_len >= min_flat_len) {
                    int32_t end_idx = j - 1;
                    // Discard if crossed during formation.
                    bool crossed_during = false;
                    if (i < n) {
                        int32_t check_end = std::min(end_idx, n - 1);
                        if (seg.query_range(i, check_end, val, val) != -1) crossed_during = true;
                    }
                    if (!crossed_during) {
                        int32_t ord = 0;
                        if (i >= 0 && i < m && bar_cloud_idx[i] != -1) {
                            ord = ++cloud_flat_counter[bar_cloud_idx[i]];
                        }
                        EventRecord rec;
                        if (populate_event_record(
                                high, low, close, atr, atr_pct_series, span_a, span_b, bar_cloud_idx,
                                n, seg, 0, line_type, i, end_idx, run_len, ord, val, val,
                                tol_atr, horizon_bars, rec)) {
                            out_buf[out_count++] = rec;
                        }
                    }
                }
                i = j;
            }
        };

        if (line_mask & 1) process_line_flats(tenkan, 0);
        if (line_mask & 2) process_line_flats(kijun, 1);
        if (line_mask & 4) process_line_flats(span_b, 2);
    }

    // 2. Tips (interior cloud peaks/troughs).
    // CAUSAL FIX: start_idx = tip_idx (where the peak formed), end_idx = cloud_end (c.end),
    // because a tip is only confirmed as the absolute cloud extreme once the cloud flips color!
    if (include_mask & 2) {
        auto emit_tip = [&](int32_t line_type, int32_t tip_idx, int32_t cloud_end_idx, double val) {
            if (out_count >= max_out || !std::isfinite(val) || std::fabs(val) <= eps) return;
            if (cloud_end_idx >= n) return; // cloud not yet finished -> tip not causally confirmed
            EventRecord rec;
            if (populate_event_record(
                    high, low, close, atr, atr_pct_series, span_a, span_b, bar_cloud_idx,
                    n, seg, 1, line_type, tip_idx, cloud_end_idx, std::max(1, cloud_end_idx - tip_idx + 1), 0,
                    val, val, tol_atr, horizon_bars, rec)) {
                out_buf[out_count++] = rec;
            }
        };

        if (line_mask & (4 | 8)) {
            for (const auto& c : clouds) {
                if (out_count >= max_out) break;
                int32_t s = std::max(0, c.start);
                int32_t e = std::min(c.end, m - 1);
                if (e - s < 2 || e >= n) continue;
                double max_v = -std::numeric_limits<double>::infinity();
                int32_t max_i = -1, max_line = -1;
                double min_v = std::numeric_limits<double>::infinity();
                int32_t min_i = -1, min_line = -1;
                for (int32_t k = s; k <= e; ++k) {
                    if (std::isfinite(span_a[k])) {
                        if (span_a[k] > max_v) { max_v = span_a[k]; max_i = k; max_line = 3; }
                        if (span_a[k] < min_v) { min_v = span_a[k]; min_i = k; min_line = 3; }
                    }
                    if (std::isfinite(span_b[k])) {
                        if (span_b[k] > max_v) { max_v = span_b[k]; max_i = k; max_line = 2; }
                        if (span_b[k] < min_v) { min_v = span_b[k]; min_i = k; min_line = 2; }
                    }
                }
                if (max_i > s && max_i < e && (line_mask & (max_line == 2 ? 4 : 8))) emit_tip(max_line, max_i, e, max_v);
                if (min_i > s && min_i < e && min_i != max_i && (line_mask & (min_line == 2 ? 4 : 8))) emit_tip(min_line, min_i, e, min_v);
            }
        }
        auto proc_tip_line = [&](const std::vector<double>& line, int32_t line_type) {
            const int32_t lm = static_cast<int32_t>(line.size());
            for (const auto& c : clouds) {
                if (out_count >= max_out) break;
                int32_t s = std::max(0, c.start);
                int32_t e = std::min(c.end, lm - 1);
                if (e - s < 2 || e >= n) continue;
                double max_v = -std::numeric_limits<double>::infinity();
                double min_v = std::numeric_limits<double>::infinity();
                int32_t max_i = -1, min_i = -1;
                for (int32_t k = s; k <= e; ++k) {
                    if (!std::isfinite(line[k])) continue;
                    if (line[k] > max_v) { max_v = line[k]; max_i = k; }
                    if (line[k] < min_v) { min_v = line[k]; min_i = k; }
                }
                if (max_i > s && max_i < e) emit_tip(line_type, max_i, e, max_v);
                if (min_i > s && min_i < e && min_i != max_i) emit_tip(line_type, min_i, e, min_v);
            }
        };
        if (line_mask & 1) proc_tip_line(tenkan, 0);
        if (line_mask & 2) proc_tip_line(kijun, 1);
    }

    // 3. Bermuda zones (use the approached edge as level, opposite edge recorded).
    if (include_mask & 4) {
        for (const auto& c : clouds) {
            if (out_count >= max_out) break;
            if (c.end >= n) continue;
            double cloud_lo = std::numeric_limits<double>::infinity();
            double cloud_hi = -std::numeric_limits<double>::infinity();
            for (int32_t k = c.start; k <= c.end; ++k) {
                if (span_a[k] < cloud_lo) cloud_lo = span_a[k];
                if (span_b[k] < cloud_lo) cloud_lo = span_b[k];
                if (span_a[k] > cloud_hi) cloud_hi = span_a[k];
                if (span_b[k] > cloud_hi) cloud_hi = span_b[k];
            }
            if (!std::isfinite(cloud_lo) || !std::isfinite(cloud_hi) || cloud_hi < cloud_lo) continue;
            if (seg.query_range(c.start, c.end, cloud_lo, cloud_hi) != -1) continue;

            // Choose near edge relative to price at c.end.
            double ref_p = close[c.end];
            bool above = ref_p >= (cloud_lo + cloud_hi) * 0.5;
            double entry_edge = above ? cloud_hi : cloud_lo;
            double other_edge = above ? cloud_lo : cloud_hi;

            EventRecord rec;
            if (populate_event_record(
                    high, low, close, atr, atr_pct_series, span_a, span_b, bar_cloud_idx,
                    n, seg, 2, 4, c.start, c.end, c.end - c.start + 1, 0,
                    entry_edge, other_edge, tol_atr, horizon_bars, rec)) {
                out_buf[out_count++] = rec;
            }
        }
    }

    return out_count;
}

// Fast C++ 1m intra-candle barrier & MAE/MFE resolver for a batch of events over one 1m slice.
// STRICTLY CAUSAL / ZERO-LOOKAHEAD:
//   - Does NOT check SL/TP until the 1m candle ACTUALLY fills `entry` (low <= entry <= high).
//   - Tracks MAE/MFE strictly AFTER the fill minute (or after zone-entry minute for near-miss).
//   - Checks SL BEFORE TP when both hit inside the same 1m candle (conservative).
//   - done1/done15 encoding: 0 = waiting for fill, 1 = filled & racing, 2 = finished (SL/TP hit).
void resolve_barriers_1m(
    const int64_t* ts_1m,
    const double* high_1m,
    const double* low_1m,
    int32_t n_1m,
    const int64_t* ev_start_ts,
    const int64_t* ev_end_ts,
    const double* ev_entry,
    const double* ev_atr,
    const int32_t* ev_is_long,
    int32_t n_ev,
    int32_t* done1,
    double* res1,
    int32_t* done15,
    double* res15,
    double* mae_out,
    double* mfe_out,
    int32_t* touched_out
) {
    if (!ts_1m || !high_1m || !low_1m || n_1m <= 0 || n_ev <= 0) return;

    for (int32_t idx = 0; idx < n_ev; ++idx) {
        int64_t t0 = ev_start_ts[idx];
        int64_t t1 = ev_end_ts[idx];
        const int64_t* it0 = std::lower_bound(ts_1m, ts_1m + n_1m, t0);
        if (it0 == ts_1m + n_1m || *it0 > t1) continue;
        const int64_t* it1 = std::upper_bound(it0, ts_1m + n_1m, t1);
        int32_t i0 = static_cast<int32_t>(it0 - ts_1m);
        int32_t i1 = static_cast<int32_t>(it1 - ts_1m);
        if (i1 <= i0) continue;

        double entry = ev_entry[idx];
        double atr = std::max(ev_atr[idx], std::fabs(entry) * 1e-4);
        bool is_long = (ev_is_long[idx] != 0);
        double sl1 = is_long ? (entry - atr) : (entry + atr);
        double tp1 = is_long ? (entry + 2.0 * atr) : (entry - 2.0 * atr);
        double sl15 = is_long ? (entry - 1.5 * atr) : (entry + 1.5 * atr);
        double tp15 = is_long ? (entry + 3.0 * atr) : (entry - 3.0 * atr);

        double mae = mae_out[idx];
        double mfe = mfe_out[idx];
        int32_t d1 = done1[idx];
        double r1 = res1[idx];
        int32_t d15 = done15[idx];
        double r15 = res15[idx];
        bool filled = (touched_out[idx] != 0);

        for (int32_t k = i0; k < i1; ++k) {
            double h = high_1m[k];
            double l = low_1m[k];

            if (!filled) {
                // Wait for TRUE limit-order touch at exact `entry` before starting the race!
                if (l <= entry && h >= entry) {
                    filled = true;
                    touched_out[idx] = 1;
                    d1 = 1;
                    d15 = 1;
                    // On the fill candle itself, record adverse excursion past entry (no free TP!).
                    double adv0 = is_long ? (entry - l) / atr : (h - entry) / atr;
                    if (adv0 > mae) mae = adv0;
                    if (is_long ? (l <= sl1) : (h >= sl1)) { r1 = -1.0; d1 = 2; }
                    if (is_long ? (l <= sl15) : (h >= sl15)) { r15 = -1.0; d15 = 2; }
                }
                continue;
            }

            double adv = is_long ? (entry - l) / atr : (h - entry) / atr;
            double fav = is_long ? (h - entry) / atr : (entry - l) / atr;
            if (adv > mae) mae = adv;
            if (fav > mfe) mfe = fav;

            if (d1 == 1) {
                bool hit_sl = is_long ? (l <= sl1) : (h >= sl1);
                bool hit_tp = is_long ? (h >= tp1) : (l <= tp1);
                if (hit_sl) { r1 = -1.0; d1 = 2; }
                else if (hit_tp) { r1 = 2.0; d1 = 2; }
            }
            if (d15 == 1) {
                bool hit_sl = is_long ? (l <= sl15) : (h >= sl15);
                bool hit_tp = is_long ? (h >= tp15) : (l <= tp15);
                if (hit_sl) { r15 = -1.0; d15 = 2; }
                else if (hit_tp) { r15 = 2.0; d15 = 2; }
            }
        }
        mae_out[idx] = mae;
        mfe_out[idx] = mfe;
        done1[idx] = d1;
        res1[idx] = r1;
        done15[idx] = d15;
        res15[idx] = r15;
    }
}

// Compute Bermuda zones WITH optional causal ATR(14) touch tolerance (tol_atr).
// Uses close[] to compute Wilder ATR(14); when tol_atr <= 0 behaves identically to exact touch.
int32_t compute_ichimoku_bermudas_atr(
    const double* high,
    const double* low,
    const double* close,
    int32_t n,
    int32_t tenkan_p,
    int32_t kijun_p,
    int32_t span_b_p,
    int32_t displacement,
    int32_t include_touched,
    int32_t atr_period,
    double tol_atr,
    BermudaRecord* out_buf,
    int32_t max_out
) {
    if (!high || !low || !close || n <= 0 || !out_buf || max_out <= 0) return 0;
    if (tol_atr <= 0.0) {
        return compute_ichimoku_bermudas(high, low, n, tenkan_p, kijun_p, span_b_p, displacement, include_touched, out_buf, max_out);
    }

    std::vector<double> tenkan, kijun, span_b, atr;
    compute_donchian_mid(high, low, n, tenkan_p, 0, tenkan);
    compute_donchian_mid(high, low, n, kijun_p, 0, kijun);
    compute_donchian_mid(high, low, n, span_b_p, displacement, span_b);
    compute_atr(high, low, close, n, std::max(1, atr_period), atr);

    const int32_t m = n + displacement;
    std::vector<double> span_a(m, std::numeric_limits<double>::quiet_NaN());
    for (int32_t i = 0; i < n; ++i) {
        if (std::isfinite(tenkan[i]) && std::isfinite(kijun[i])) {
            span_a[i + displacement] = (tenkan[i] + kijun[i]) * 0.5;
        }
    }

    const auto clouds = build_cloud_segments(span_a, span_b);
    TouchSegTree seg;
    seg.build(low, high, n);

    int32_t out_count = 0;
    for (const auto& c : clouds) {
        if (out_count >= max_out) break;
        if (c.end >= n) continue;

        double cloud_lo = std::numeric_limits<double>::infinity();
        double cloud_hi = -std::numeric_limits<double>::infinity();
        for (int32_t k = c.start; k <= c.end; ++k) {
            if (span_a[k] < cloud_lo) cloud_lo = span_a[k];
            if (span_b[k] < cloud_lo) cloud_lo = span_b[k];
            if (span_a[k] > cloud_hi) cloud_hi = span_a[k];
            if (span_b[k] > cloud_hi) cloud_hi = span_b[k];
        }
        if (!std::isfinite(cloud_lo) || !std::isfinite(cloud_hi) || cloud_hi < cloud_lo) continue;

        // Check formation untouched (exact check during formation preserves real Bermuda geometry).
        if (seg.query_range(c.start, c.end, cloud_lo, cloud_hi) != -1) continue;

        int32_t touch_idx = -1;
        for (int32_t i = c.end + 1; i < n; ++i) {
            double a = (i > 0) ? atr[i - 1] : atr[i];
            if (!std::isfinite(a) || a <= 0.0) a = (cloud_lo + cloud_hi) * 0.005;
            double pad = tol_atr * a;
            if (high[i] >= cloud_lo - pad && low[i] <= cloud_hi + pad) {
                touch_idx = i;
                break;
            }
        }
        if (touch_idx != -1 && !include_touched) continue;

        BermudaRecord rec;
        rec.start_idx = c.start;
        rec.end_idx = c.end;
        rec.touch_idx = touch_idx;
        rec.mitigated = (touch_idx != -1) ? 1 : 0;
        rec.is_bullish = (span_a[c.start] >= span_b[c.start]) ? 1 : 0;
        rec.cloud_len = c.end - c.start + 1;
        rec.low_price = cloud_lo;
        rec.high_price = cloud_hi;
        out_buf[out_count++] = rec;
    }
    return out_count;
}

// ATR-aware helper for Flats & Tips chart overlays (uses causal atr[i-1] touch tolerance).
static bool populate_level_metrics_atr(
    const double* high,
    const double* low,
    const std::vector<double>& atr,
    int32_t bar_count,
    const TouchSegTree& seg,
    int32_t line_type,
    int32_t start_idx,
    int32_t end_idx,
    int32_t run_len,
    double val,
    double tol_atr,
    double max_pen_pct,
    double min_r,
    LevelRecord& rec
) {
    if (tol_atr <= 0.0) {
        return populate_level_metrics(high, low, bar_count, seg, line_type, start_idx, end_idx, run_len, val, 0.0, max_pen_pct, min_r, rec);
    }
    const double eps = 1e-12;
    if (!std::isfinite(val) || std::fabs(val) <= eps) return false;

    int32_t touch_start = end_idx + 1;
    int32_t touch_idx = (touch_start < bar_count)
        ? find_first_atr_approach(high, low, atr, bar_count, touch_start, bar_count - 1, val, tol_atr, seg)
        : -1;
    int32_t peak_idx = -1;
    int32_t is_long = 1;
    double pen_pct = 0.0;
    double max_r = 0.0;
    double sl_price = val;
    double tp_price = val;

    if (touch_idx != -1) {
        int32_t ref_idx = (touch_idx > 0) ? (touch_idx - 1) : touch_idx;
        double ref_mid = (high[ref_idx] + low[ref_idx]) * 0.5;
        bool from_above = (ref_mid >= val);
        is_long = from_above ? 1 : 0;

        double depth = from_above ? (val - low[touch_idx]) : (high[touch_idx] - val);
        if (depth < 0.0) depth = 0.0;
        pen_pct = (depth / val) * 100.0;
        if (max_pen_pct >= 0.0 && pen_pct > max_pen_pct) return false;

        int32_t touch2_idx = (touch_idx + 1 < bar_count)
            ? find_first_atr_approach(high, low, atr, bar_count, touch_idx + 1, bar_count - 1, val, tol_atr, seg)
            : -1;
        int32_t range_start = touch_idx + 1;
        int32_t range_end = (touch2_idx != -1) ? touch2_idx : (bar_count - 1);

        double a_ref = (ref_idx >= 0 && std::isfinite(atr[ref_idx]) && atr[ref_idx] > eps) ? atr[ref_idx] : std::fabs(val) * 0.005;
        double risk = std::max(depth, 0.25 * a_ref); // prevents R explosion on near-misses
        if (range_start <= range_end) {
            double reward = 0.0;
            if (from_above) {
                sl_price = val - risk;
                auto [max_fav, max_i] = seg.query_max_high_with_idx(range_start, range_end);
                if (std::isfinite(max_fav) && max_fav > val) { reward = max_fav - val; tp_price = max_fav; peak_idx = max_i; }
                else { tp_price = val; peak_idx = touch_idx; }
            } else {
                sl_price = val + risk;
                auto [min_fav, min_i] = seg.query_min_low_with_idx(range_start, range_end);
                if (std::isfinite(min_fav) && min_fav < val) { reward = val - min_fav; tp_price = min_fav; peak_idx = min_i; }
                else { tp_price = val; peak_idx = touch_idx; }
            }
            max_r = reward / risk;
        }
        if (min_r > 0.0 && max_r < min_r) return false;
    }

    rec.line_type = line_type;
    rec.start_idx = start_idx;
    rec.end_idx = end_idx;
    rec.touch_idx = touch_idx;
    rec.peak_idx = peak_idx;
    rec.run_len = run_len;
    rec.mitigated = (touch_idx != -1) ? 1 : 0;
    rec.is_long = is_long;
    rec.price = val;
    rec.pen_pct = pen_pct;
    rec.max_r = max_r;
    rec.sl_price = sl_price;
    rec.tp_price = tp_price;
    return true;
}

int32_t compute_ichimoku_flats_atr(
    const double* high,
    const double* low,
    const double* close,
    int32_t n,
    int32_t tenkan_p,
    int32_t kijun_p,
    int32_t span_b_p,
    int32_t displacement,
    int32_t line_mask,
    int32_t min_len,
    int32_t atr_period,
    double tol_atr,
    double max_pen_pct,
    double min_r,
    LevelRecord* out_buf,
    int32_t max_out
) {
    if (!high || !low || !close || n <= 0 || !out_buf || max_out <= 0) return 0;
    if (tol_atr <= 0.0) {
        return compute_ichimoku_flats(high, low, n, tenkan_p, kijun_p, span_b_p, displacement, line_mask, min_len, 0.0, max_pen_pct, min_r, out_buf, max_out);
    }
    if (min_len < 1) min_len = 1;
    std::vector<double> atr;
    compute_atr(high, low, close, n, std::max(1, atr_period), atr);
    TouchSegTree seg;
    seg.build(low, high, n);
    const double eps = 1e-12;
    int32_t out_count = 0;

    auto proc = [&](const std::vector<double>& line, int32_t line_type) {
        const int32_t m = static_cast<int32_t>(line.size());
        int32_t i = 0;
        while (i < m && out_count < max_out) {
            if (!std::isfinite(line[i])) { ++i; continue; }
            double val = line[i];
            int32_t j = i + 1;
            while (j < m && std::isfinite(line[j]) && std::fabs(line[j] - val) <= eps * std::max(1.0, std::fabs(val))) ++j;
            int32_t run_len = j - i;
            if (run_len >= min_len) {
                int32_t end_idx = j - 1;
                if (i < n && seg.query_range(i, std::min(end_idx, n - 1), val, val) != -1) { i = j; continue; }
                LevelRecord rec;
                if (populate_level_metrics_atr(high, low, atr, n, seg, line_type, i, end_idx, run_len, val, tol_atr, max_pen_pct, min_r, rec)) {
                    out_buf[out_count++] = rec;
                }
            }
            i = j;
        }
    };
    if (line_mask & 1) { std::vector<double> t; compute_donchian_mid(high, low, n, tenkan_p, 0, t); proc(t, 0); }
    if (line_mask & 2) { std::vector<double> k; compute_donchian_mid(high, low, n, kijun_p, 0, k); proc(k, 1); }
    if (line_mask & 4) { std::vector<double> sb; compute_donchian_mid(high, low, n, span_b_p, displacement, sb); proc(sb, 2); }
    return out_count;
}

int32_t compute_ichimoku_tips_atr(
    const double* high,
    const double* low,
    const double* close,
    int32_t n,
    int32_t tenkan_p,
    int32_t kijun_p,
    int32_t span_b_p,
    int32_t displacement,
    int32_t line_mask,
    int32_t atr_period,
    double tol_atr,
    double max_pen_pct,
    double min_r,
    LevelRecord* out_buf,
    int32_t max_out
) {
    if (!high || !low || !close || n <= 0 || !out_buf || max_out <= 0) return 0;
    if (tol_atr <= 0.0) {
        return compute_ichimoku_tips(high, low, n, tenkan_p, kijun_p, span_b_p, displacement, line_mask, max_pen_pct, min_r, out_buf, max_out);
    }
    std::vector<double> tenkan, kijun, span_b, atr;
    compute_donchian_mid(high, low, n, tenkan_p, 0, tenkan);
    compute_donchian_mid(high, low, n, kijun_p, 0, kijun);
    compute_donchian_mid(high, low, n, span_b_p, displacement, span_b);
    compute_atr(high, low, close, n, std::max(1, atr_period), atr);

    const int32_t m = n + displacement;
    std::vector<double> span_a(m, std::numeric_limits<double>::quiet_NaN());
    for (int32_t i = 0; i < n; ++i) {
        if (std::isfinite(tenkan[i]) && std::isfinite(kijun[i])) span_a[i + displacement] = (tenkan[i] + kijun[i]) * 0.5;
    }
    const auto clouds = build_cloud_segments(span_a, span_b);
    TouchSegTree seg;
    seg.build(low, high, n);
    const double eps = 1e-12;
    int32_t out_count = 0;

    auto emit_tip = [&](int32_t line_type, int32_t tip_idx, double val) {
        if (out_count >= max_out || !std::isfinite(val) || std::fabs(val) <= eps) return;
        LevelRecord rec;
        if (populate_level_metrics_atr(high, low, atr, n, seg, line_type, tip_idx, tip_idx, 1, val, tol_atr, max_pen_pct, min_r, rec)) {
            out_buf[out_count++] = rec;
        }
    };
    if (line_mask & (4 | 8)) {
        for (const auto& c : clouds) {
            int32_t s = std::max(0, c.start), e = std::min(c.end, m - 1);
            if (e - s < 2) continue;
            double max_v = -std::numeric_limits<double>::infinity(), min_v = std::numeric_limits<double>::infinity();
            int32_t max_i = -1, max_line = -1, min_i = -1, min_line = -1;
            for (int32_t k = s; k <= e; ++k) {
                if (std::isfinite(span_a[k])) { if (span_a[k] > max_v) { max_v = span_a[k]; max_i = k; max_line = 3; } if (span_a[k] < min_v) { min_v = span_a[k]; min_i = k; min_line = 3; } }
                if (std::isfinite(span_b[k])) { if (span_b[k] > max_v) { max_v = span_b[k]; max_i = k; max_line = 2; } if (span_b[k] < min_v) { min_v = span_b[k]; min_i = k; min_line = 2; } }
            }
            if (max_i > s && max_i < e && (line_mask & (max_line == 2 ? 4 : 8))) emit_tip(max_line, max_i, max_v);
            if (min_i > s && min_i < e && min_i != max_i && (line_mask & (min_line == 2 ? 4 : 8))) emit_tip(min_line, min_i, min_v);
        }
    }
    auto proc_t = [&](const std::vector<double>& line, int32_t line_type) {
        const int32_t lm = static_cast<int32_t>(line.size());
        for (const auto& c : clouds) {
            int32_t s = std::max(0, c.start), e = std::min(c.end, lm - 1);
            if (e - s < 2) continue;
            double max_v = -std::numeric_limits<double>::infinity(), min_v = std::numeric_limits<double>::infinity();
            int32_t max_i = -1, min_i = -1;
            for (int32_t k = s; k <= e; ++k) {
                if (!std::isfinite(line[k])) continue;
                if (line[k] > max_v) { max_v = line[k]; max_i = k; }
                if (line[k] < min_v) { min_v = line[k]; min_i = k; }
            }
            if (max_i > s && max_i < e) emit_tip(line_type, max_i, max_v);
            if (min_i > s && min_i < e && min_i != max_i) emit_tip(line_type, min_i, min_v);
        }
    };
    if (line_mask & 1) proc_t(tenkan, 0);
    if (line_mask & 2) proc_t(kijun, 1);
    return out_count;
}

} // extern "C"
