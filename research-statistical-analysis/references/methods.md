# Statistical methods, selection and interpretation

## Analysis population before estimation

Every enabled table retains all original source rows and byte snapshots. Numeric
conversion follows explicit decimal/thousands separators; unconverted, nonfinite,
blank and declared-missing values remain missing. Missingness is handled separately
for each analysis using complete cases for its fields, not silent table-wide
listwise deletion. There is no imputation or population-statistic inference.

Exact raw-row identity determines duplicate exclusion; it is double opt-in. Key
conflicts are retained. Outliers are flagged with 1.5×IQR fences and robust MAD
$z=0.67448975(x-\mathrm{median})/\mathrm{MAD}$, threshold $|z|>3.5$; a zero MAD
makes the robust-z rule undefined rather than zero-filled. Neither rule deletes
observations automatically.

## Descriptive definitions

Sample SD and variance use $n-1$. Quantiles use NumPy's linear/Type-7 convention.
Skewness and excess kurtosis use central moments with denominator $n$, and this is
reported separately from sample SD. The mean CI is $\bar{x}\pm t_{1-\alpha/2,n-1}s/\sqrt n$.
Its interval is for the location estimand under the stated model—not a range for
individual observations.

## Normality and variance diagnostics

When SciPy is already installed and $3\le n\le5000$, Shapiro–Wilk is used.
Otherwise the fallback is the asymptotic Jarque–Bera statistic

$$JB=\frac n6\left(S^2+\frac{(K-3)^2}{4}\right),\qquad df=2.$$

The fallback is explicitly unreliable for small samples. Normality is diagnosed on
aligned first-minus-second differences for paired t decisions. Brown–Forsythe uses
absolute deviations from group medians. Diagnostics support a fixed selection rule;
they are not an instruction to try methods until one is significant.

### Automatic group-selection tree

- Two independent continuous groups: Welch t by default. Mann–Whitney is selected if
  the outcome is ordinal, any group has $n<8$, any group has $n<30$ with normality
  $p<0.01$, or any group has more than 10% IQR outliers. Auto never switches to
  pooled Student t.
- Three or more independent groups: Kruskal–Wallis under the same ordinal/small/
  severe-non-normal/outlier conditions; otherwise Welch ANOVA if Brown–Forsythe
  $p<\alpha$, classical one-way ANOVA otherwise. The full thresholds and selected
  rule are saved with each result.
- Paired: apply the same ordinal/small/severe-non-normal/outlier rule to the
  difference variable. The selected method is Wilcoxon signed rank when triggered,
  paired t otherwise. Brown–Forsythe is not a paired-design selector.

These deterministic heuristics do not eliminate scientific judgment or guarantee
correct model choice for every distribution. A pre-specified case workorder can
select an explicit method, with the reason kept visible.

## Effects and intervals

### Two-group and paired comparisons

Welch/Student reports first-minus-second mean difference and its t interval.
Hedges $g=Jd$, $J=1-3/[4(n_1+n_2)-9]$, uses pooled SD and preserves first-minus-
second sign; its CI is a labelled normal approximation. The same confidence level
is propagated into familywise pairwise effect intervals.

Mann–Whitney uses tie-corrected normal approximation with continuity correction.
Hodges–Lehmann is the median of all first-minus-second pairwise differences;
rank-biserial $r=2U_1/(n_1n_2)-1$ and HL receive deterministic within-group
bootstrap CIs. Mann–Whitney tests stochastic ordering/distribution shift, not
necessarily a median difference without additional shape assumptions.

Paired t reports $d_z=\bar d/s_d$ with an explicitly approximate normal CI using
$SE=\sqrt{1/n+d_z^2/[2(n-1)]}$. Wilcoxon drops zero differences for ranks and
records them; matched rank-biserial is $(W_+-W_-)/(W_++W_-)$. Its CI resamples
aligned pairs and removes zeros within each resample. Walsh-median CI is also
paired bootstrap. Both p-values are documented normal approximations.

### Multi-group effects

Classical ANOVA reports $\eta^2=SS_B/SS_T$ and
$\omega^2=(SS_B-df_B\,MS_W)/(SS_T+MS_W)$; negative omega estimates are not
truncated. Deterministic within-group bootstrap CIs are calculated for both.
Welch ANOVA uses weights $n_i/s_i^2$ and its corrected F/df; eta/omega and intervals
remain explicitly unadjusted classical sums-of-squares effects, not Welch-adjusted
effects.

Kruskal–Wallis uses tie-corrected H and reports $\epsilon^2=H/(N-1)$ with this exact
formula. The default enabled bootstrap gives a within-group percentile interval;
disabling it leaves the interval explicitly unavailable.

For requested posthoc analysis, all pairwise Welch or Mann–Whitney p-values receive
Holm correction. Mean/location and effect intervals use familywise confidence
$1-\alpha/m$, where $m=k(k-1)/2$. Only adjusted p-values drive posthoc decisions.

### Correlation and categorical association

Pearson reports r, t with $n-2$ df, Fisher-z CI and a descriptive OLS line. Auto
requires continuous fields, n≥30, both normality p≥0.01, |Pearson−Spearman|≤0.20,
no IQR outliers and no simple-OLS Cook's D>4/n; otherwise Spearman is used.
Spearman uses average ranks, an asymptotic t p-value and paired-row bootstrap CI;
optional label permutation uses a plus-one corrected deterministic p-value.

Contingency analysis reports observed/expected counts and uncorrected Cramér’s V
$\sqrt{\chi^2/[n(\min(R,C)-1)]}$ with paired-row bootstrap CI. Two-sided Fisher
sums fixed-margin probabilities no greater than the observed table within a stated
tolerance. The sample OR has first-row-versus-second-row orientation; its log-Wald
CI requires all cells positive. No Haldane correction is silently introduced.
Sparse RxC requires fixed-margin permutation/Monte Carlo or remains partial.

### Regression

OLS includes an intercept and reports coefficients, conventional or planned HC3
SE, t intervals, R²/adjusted R², residual RMSE and df. HC3 covariance is

$$(X'X)^{-1}X'\operatorname{diag}\{(e_i/(1-h_{ii}))^2\}X(X'X)^{-1}.$$

Breusch–Pagan is $nR^2$ from auxiliary OLS of squared residuals on the same design,
with df equal to the predictor count and asymptotic chi-square reference. It assumes
independent observations, correct conditional mean, finite error moments and large
sample conditions, and never automatically changes SE. Cook's D and 4/n are flags,
not deletion criteria. Perfect fit makes BP and Cook summaries explicitly undefined.

## Interpretation and reproducibility

Rejection/non-rejection uses the pre-specified $\alpha$. `do_not_reject` is never
written as equivalence or evidence of no effect. Statistical significance is
separate from practical importance; a coefficient, correlation, association or
group comparison is not causal by itself. Effect intervals are percentile/normal
approximations where labelled, not exact guarantees. Monte Carlo resolution,
random seeds and valid resample counts remain in structured outputs.

Internal regularized incomplete beta/gamma functions implement t/F/chi-square
probabilities; t quantiles use bisection. Synthetic tests compare the t CDF with
independent numerical density integration and OLS/HC3/BP with independent NumPy
matrix calculations. Reconciliation rereads row exports, recomputes descriptive
means, and verifies original/code hashes before allowing complete status.
