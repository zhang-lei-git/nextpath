module.exports = {
  "cohort_year": 2027,
  "admission_region": "西安城六区",
  "target_school": "西安市第六中学",
  "preferred_zones": [
    "碑林区",
    "雁塔区",
    "曲江新区"
  ],
  "latest_exam": {
    "id": "example-exam-3",
    "name": "三模（示例）",
    "exam_date": "2027-03-25",
    "total_score": 581,
    "inclusive_total_score": 581,
    "physical_score": 60,
    "score_includes_pe": true,
    "total_full_mark": 640,
    "class_rank": 18,
    "analysis_status": "completed",
    "scores": {
      "chinese": 108,
      "math": 114,
      "english": 97,
      "physics": 75,
      "politics": 76,
      "history": 51,
      "pe": 60
    }
  },
  "first_screen": {
    "score": "581"
  },
  "forecast": {
    "tier": "优质高中竞争范围",
    "has_distinct_views": true,
    "preferred_commuter_zones": [
      "碑林区",
      "雁塔区",
      "曲江新区"
    ],
    "inferred_commuter_zones": [
      "碑林区",
      "雁塔区",
      "曲江新区"
    ],
    "estimated_rank_range": [
      13800,
      21200
    ],
    "target_gap": null,
    "confidence": "low",
    "basis": [
      "参考 2026 年西安城六区 640 分制公开分段资料（考生规模约 8.05 万）与公开招生参考进行示例估算。",
      "体育成绩已录入 60/60，本次三模计分总分 581 分（文化 521 + 体育 60）。",
      "示例包含一模 566 分、二模 574 分、三模 581 分三次模考，连续稳步上升。"
    ],
    "model_version": "historical-preexam-2026.5",
    "reference_year": 2026,
    "current_rank": 17500,
    "target_rank": 16700,
    "target_rank_gap": 800,
    "position_note": "参考 2026 年城六区 640 分制公开分段曲线，综合预估约全区前 17%–26%。",
    "estimated_percentile_range": [
      17.1,
      26.3
    ],
    "current_percentile": 21.7,
    "target_percentile": 20.7,
    "target_percentile_gap": 1.0,
    "projected_total_range": [
      579,
      593
    ],
    "historical_equivalent_score_range": [
      579,
      593
    ],
    "score_bridge_method": "subject_bridge_rate_projection",
    "score_bridge_source": "西安市教育局 2026 年中考计分科目与公开分段参考资料",
    "position_method": "score_only",
    "position_channels": {
      "score_forecast": {
        "raw_total_range": [
          579,
          593
        ],
        "calibration": null,
        "joint_total_range": [
          579,
          593
        ]
      },
      "score": {
        "name": "score",
        "percentile_range": [
          17.1,
          26.3
        ],
        "center": 21.7,
        "uncertainty_pp": 4.6,
        "sample_count": 3,
        "method": "score_bridge",
        "difficulty_applied": false
      }
    },
    "position_conflict_pp": null,
    "current_snapshot": {
      "title": "仅看卷面分",
      "total_range": [
        581,
        581
      ],
      "total_full_mark": 640,
      "tier": "优质高中竞争范围",
      "estimated_rank_range": [
        18100,
        22300
      ],
      "estimated_percentile_range": [
        22.5,
        27.7
      ],
      "current_percentile": 25.1,
      "target_percentile_gap": 4.4,
      "target_rank_gap": 3500,
      "summary": "按本次 581 卷面分直算 2026 年 640 分制分段参考位置。",
      "confidence": "low",
      "range_usable": false,
      "position_available": true,
      "school_scope": "优质普通高中参考范围",
      "clarity": "初步估算",
      "school_tiers": {
        "reach": [
          "西安市第六中学",
          "西安市西光中学",
          "西安市第七十五中学"
        ],
        "match": [
          "西安电子科技大学附属中学",
          "西安市曲江第二中学",
          "西安市西航一中"
        ],
        "safe": [
          "西安市第八十二中学",
          "西安市经开第三中学",
          "西安雁南中学"
        ]
      },
      "school_candidates": {
        "reach": [
          "西安市第六中学",
          "西安市西光中学",
          "西安市第七十五中学"
        ],
        "match": [
          "西安电子科技大学附属中学",
          "西安市曲江第二中学",
          "西安市西航一中"
        ],
        "safe": [
          "西安市第八十二中学",
          "西安市经开第三中学",
          "西安雁南中学"
        ]
      },
      "school_guardrails": {
        "西安市第六中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            588,
            588
          ],
          "commuter_zone": "碑林区",
          "school_nature": "公办",
          "reference_rank": 16700
        },
        "西安市西光中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            584,
            584
          ],
          "commuter_zone": "新城区",
          "school_nature": "公办",
          "reference_rank": 18600
        },
        "西安市第七十五中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            583,
            583
          ],
          "commuter_zone": "未央区",
          "school_nature": "公办",
          "reference_rank": 19000
        },
        "西安电子科技大学附属中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            582,
            584
          ],
          "commuter_zone": "雁塔区",
          "school_nature": "公办",
          "reference_rank": 19000
        },
        "西安市曲江第二中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            580,
            580
          ],
          "commuter_zone": "曲江新区",
          "school_nature": "公办",
          "reference_rank": 20600
        },
        "西安市西航一中": {
          "confidence_grade": "B_high",
          "display_interval": [
            579,
            579
          ],
          "commuter_zone": "未央区",
          "school_nature": "公办",
          "reference_rank": 21200
        },
        "西安市第八十二中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            571,
            571
          ],
          "commuter_zone": "碑林区",
          "school_nature": "公办",
          "reference_rank": 25600
        },
        "西安市经开第三中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            569,
            569
          ],
          "commuter_zone": "经开区",
          "school_nature": "公办",
          "reference_rank": 26800
        },
        "西安雁南中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            563,
            563
          ],
          "commuter_zone": "雁塔区",
          "school_nature": "民办",
          "reference_rank": 29800
        }
      },
      "school_fit": {
        "西安市第六中学": {
          "label": "偏冲 · 接近参考线",
          "rank_range": [
            15200,
            18200
          ]
        },
        "西安市西光中学": {
          "label": "偏冲 · 接近参考线",
          "rank_range": [
            17100,
            20100
          ]
        },
        "西安市第七十五中学": {
          "label": "偏冲 · 接近参考线",
          "rank_range": [
            17500,
            20500
          ]
        },
        "西安电子科技大学附属中学": {
          "label": "近期水平基本匹配",
          "rank_range": [
            17500,
            20500
          ]
        },
        "西安市曲江第二中学": {
          "label": "近期水平基本匹配",
          "rank_range": [
            19100,
            22100
          ]
        },
        "西安市西航一中": {
          "label": "近期水平基本匹配",
          "rank_range": [
            19700,
            22700
          ]
        },
        "西安市第八十二中学": {
          "label": "有一定备选余量",
          "rank_range": [
            24100,
            27100
          ]
        },
        "西安市经开第三中学": {
          "label": "有一定备选余量",
          "rank_range": [
            25300,
            28300
          ]
        },
        "西安雁南中学": {
          "label": "备选余量较大",
          "rank_range": [
            28300,
            31300
          ]
        }
      },
      "parent_reasons": [
        "按本次 581 卷面分直算 2026 年分段参考位置，约全区 18,100–22,300 名。",
        "可优先关注碑林区、雁塔区、曲江新区对应分段学校，后续随模考更新。"
      ],
      "representative_schools": [
        "西安市第六中学",
        "西安电子科技大学附属中学",
        "西安市第八十二中学"
      ],
      "school_discovery_message": "可以先了解这些学校，后续随模考成绩和招生信息更新关注范围。"
    },
    "reasonable_projection": {
      "title": "综合预估",
      "total_range": [
        579,
        593
      ],
      "total_full_mark": 640,
      "tier": "优质高中竞争范围",
      "estimated_rank_range": [
        13800,
        21200
      ],
      "estimated_percentile_range": [
        17.1,
        26.3
      ],
      "current_percentile": 21.7,
      "target_percentile_gap": 1.0,
      "target_rank_gap": 800,
      "summary": "结合三次模考连续上升表现，预估中心约 586 分、全区约 17,500 名。",
      "confidence": "low",
      "range_usable": false,
      "position_available": true,
      "school_scope": "优质普通高中参考范围",
      "clarity": "初步估算",
      "school_tiers": {
        "reach": [
          "西安市第二十六中学",
          "西北大学附属中学",
          "西安高级中学",
          "西安市第六中学"
        ],
        "match": [
          "西安市西光中学",
          "西安市第七十五中学",
          "西安电子科技大学附属中学"
        ],
        "safe": [
          "西安市曲江第二中学",
          "西安市西航一中",
          "西安市第八十二中学",
          "西安市经开第三中学"
        ]
      },
      "school_candidates": {
        "reach": [
          "西安市第二十六中学",
          "西北大学附属中学",
          "西安高级中学",
          "西安市第六中学"
        ],
        "match": [
          "西安市西光中学",
          "西安市第七十五中学",
          "西安电子科技大学附属中学"
        ],
        "safe": [
          "西安市曲江第二中学",
          "西安市西航一中",
          "西安市第八十二中学",
          "西安市经开第三中学"
        ]
      },
      "school_guardrails": {
        "西安市第二十六中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            596,
            597
          ],
          "commuter_zone": "碑林区",
          "school_nature": "公办",
          "reference_rank": 12300
        },
        "西北大学附属中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            595,
            597
          ],
          "commuter_zone": "碑林区",
          "school_nature": "公办",
          "reference_rank": 12600
        },
        "西安高级中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            588,
            588
          ],
          "commuter_zone": "莲湖区",
          "school_nature": "公办",
          "reference_rank": 16300
        },
        "西安市第六中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            588,
            588
          ],
          "commuter_zone": "碑林区",
          "school_nature": "公办",
          "reference_rank": 16700
        },
        "西安市西光中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            584,
            584
          ],
          "commuter_zone": "新城区",
          "school_nature": "公办",
          "reference_rank": 18600
        },
        "西安市第七十五中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            583,
            583
          ],
          "commuter_zone": "未央区",
          "school_nature": "公办",
          "reference_rank": 19000
        },
        "西安电子科技大学附属中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            582,
            584
          ],
          "commuter_zone": "雁塔区",
          "school_nature": "公办",
          "reference_rank": 19000
        },
        "西安市曲江第二中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            580,
            580
          ],
          "commuter_zone": "曲江新区",
          "school_nature": "公办",
          "reference_rank": 20600
        },
        "西安市西航一中": {
          "confidence_grade": "B_high",
          "display_interval": [
            579,
            579
          ],
          "commuter_zone": "未央区",
          "school_nature": "公办",
          "reference_rank": 21200
        },
        "西安市第八十二中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            571,
            571
          ],
          "commuter_zone": "碑林区",
          "school_nature": "公办",
          "reference_rank": 25600
        },
        "西安市经开第三中学": {
          "confidence_grade": "B_high",
          "display_interval": [
            569,
            569
          ],
          "commuter_zone": "经开区",
          "school_nature": "公办",
          "reference_rank": 26800
        }
      },
      "school_fit": {
        "西安市第二十六中学": {
          "label": "需要更好的发挥",
          "rank_range": [
            10900,
            13800
          ]
        },
        "西北大学附属中学": {
          "label": "需要更好的发挥",
          "rank_range": [
            11200,
            14100
          ]
        },
        "西安高级中学": {
          "label": "偏冲 · 接近参考线",
          "rank_range": [
            14800,
            17800
          ]
        },
        "西安市第六中学": {
          "label": "偏冲 · 接近参考线",
          "rank_range": [
            15200,
            18200
          ]
        },
        "西安市西光中学": {
          "label": "近期水平基本匹配",
          "rank_range": [
            17100,
            20100
          ]
        },
        "西安市第七十五中学": {
          "label": "近期水平基本匹配",
          "rank_range": [
            17500,
            20500
          ]
        },
        "西安电子科技大学附属中学": {
          "label": "近期水平基本匹配",
          "rank_range": [
            17500,
            20500
          ]
        },
        "西安市曲江第二中学": {
          "label": "有一定备选余量",
          "rank_range": [
            19100,
            22100
          ]
        },
        "西安市西航一中": {
          "label": "有一定备选余量",
          "rank_range": [
            19700,
            22700
          ]
        },
        "西安市第八十二中学": {
          "label": "备选余量较大",
          "rank_range": [
            24100,
            27100
          ]
        },
        "西安市经开第三中学": {
          "label": "备选余量较大",
          "rank_range": [
            25300,
            28300
          ]
        }
      },
      "parent_reasons": [
        "结合近三次模考连续提分趋势，综合预估约 579–593 分（全区约 13,800–21,200 名）。",
        "可结合碑林区、雁塔区、曲江新区冲稳保梯度持续跟踪后续模考。"
      ],
      "representative_schools": [
        "西安市第六中学",
        "西安电子科技大学附属中学",
        "西安市曲江第二中学"
      ],
      "school_discovery_message": "可以先了解这些学校，后续随模考成绩和招生信息更新关注范围。"
    },
    "exam_outcomes": [
      {
        "title": "正常发挥",
        "total_range": [
          583,
          589
        ],
        "total_full_mark": 640,
        "tier": "优质高中竞争范围",
        "estimated_rank_range": [
          15900,
          19100
        ],
        "estimated_percentile_range": null,
        "current_percentile": null,
        "target_percentile_gap": null,
        "target_rank_gap": null,
        "summary": "",
        "confidence": "low",
        "range_usable": false,
        "position_available": true,
        "school_scope": "优质普通高中参考范围",
        "clarity": "初步估算",
        "school_tiers": {
          "reach": [],
          "match": [],
          "safe": []
        },
        "school_candidates": null,
        "school_fit": {},
        "parent_reasons": [],
        "representative_schools": [
          "西安市第六中学",
          "西安市西光中学",
          "西安电子科技大学附属中学"
        ],
        "school_discovery_message": "可以先了解这些学校，后续随模考成绩和招生信息更新关注范围。",
        "key": "steady",
        "target_relation": "偏冲 · 接近参考线"
      },
      {
        "title": "发挥较好",
        "total_range": [
          589,
          593
        ],
        "total_full_mark": 640,
        "tier": "优质高中竞争范围",
        "estimated_rank_range": [
          13800,
          15900
        ],
        "estimated_percentile_range": null,
        "current_percentile": null,
        "target_percentile_gap": null,
        "target_rank_gap": null,
        "summary": "",
        "confidence": "low",
        "range_usable": false,
        "position_available": true,
        "school_scope": "优质普通高中",
        "clarity": "初步估算",
        "school_tiers": {
          "reach": [],
          "match": [],
          "safe": []
        },
        "school_candidates": null,
        "school_fit": {},
        "parent_reasons": [],
        "representative_schools": [
          "西安市第二十六中学",
          "西北大学附属中学",
          "西安高级中学"
        ],
        "school_discovery_message": "可以先了解这些学校，后续随模考成绩和招生信息更新关注范围。",
        "key": "strong",
        "target_relation": "可稳步争取目标校"
      },
      {
        "title": "保守下沿",
        "total_range": [
          579,
          583
        ],
        "total_full_mark": 640,
        "tier": "优质高中竞争范围",
        "estimated_rank_range": [
          19100,
          21200
        ],
        "estimated_percentile_range": null,
        "current_percentile": null,
        "target_percentile_gap": null,
        "target_rank_gap": null,
        "summary": "",
        "confidence": "low",
        "range_usable": false,
        "position_available": true,
        "school_scope": "优质普通高中中上段",
        "clarity": "初步估算",
        "school_tiers": {
          "reach": [],
          "match": [],
          "safe": []
        },
        "school_candidates": null,
        "school_fit": {},
        "parent_reasons": [],
        "representative_schools": [
          "西安市曲江第二中学",
          "西安市西航一中",
          "西安市第八十二中学"
        ],
        "school_discovery_message": "可以先了解这些学校，后续随模考成绩和招生信息更新关注范围。",
        "key": "variable",
        "target_relation": "需稳住薄弱学科发挥"
      }
    ],
    "prediction_level": "basic",
    "target_comparison": {
      "school": "西安市第六中学",
      "school_rank_range": [
        15200,
        18200
      ],
      "current_gap_rank_range": [
        -100,
        7100
      ],
      "projected_gap_rank_range": [
        -4400,
        6000
      ],
      "reference_year": 2026,
      "reference_score": 587.5,
      "reference_rank": 16700,
      "display_interval": [
        588,
        588
      ],
      "confidence_grade": "B_high",
      "projected_score_gap": 1.5,
      "projected_rank_gap": 800,
      "current_score_gap": 6.5,
      "current_rank_gap": 3500,
      "school_district": "碑林区",
      "school_nature": "公办",
      "risk": "边界冲刺",
      "current_relation": "偏冲 · 接近参考线",
      "projected_relation": "偏冲 · 接近参考线"
    },
    "school_tiers": {
      "reach": [
        "西安市第二十六中学",
        "西北大学附属中学",
        "西安高级中学",
        "西安市第六中学"
      ],
      "match": [
        "西安市西光中学",
        "西安市第七十五中学",
        "西安电子科技大学附属中学"
      ],
      "safe": [
        "西安市曲江第二中学",
        "西安市西航一中",
        "西安市第八十二中学",
        "西安市经开第三中学"
      ]
    },
    "missing_inputs": [
      "所在初中",
      "年级排名",
      "班型"
    ],
    "candidate_count_range": null,
    "candidate_count_confidence": "historical_working_estimate"
  },
  "change_summary": {
    "comparable": true,
    "total_delta": 7,
    "previous_exam_name": "二模"
  },
  "parent_analysis": {
    "pe_status": {
      "score": 60,
      "full_mark": 60,
      "is_full": true,
      "label": "满分基线，日常保持"
    },
    "trend_summary": "3 场趋势：总分自一模 566 分稳步升至二模 574 分、三模 581 分（累计 +15 分），班级名次由第 26 名推进至第 18 名。",
    "history": [
      {
        "id": "example-exam-1",
        "label": "一模",
        "exam_date": "2027-01-18",
        "total_score": 566,
        "class_rank": 26,
        "projected_rank_center": 20400,
        "current_rank_center": 28100,
        "scores": {
          "chinese": 104,
          "math": 108,
          "english": 96,
          "physics": 69,
          "politics": 71,
          "history": 58,
          "pe": 60
        },
        "full_mark": 640
      },
      {
        "id": "example-exam-2",
        "label": "二模",
        "exam_date": "2027-03-01",
        "total_score": 574,
        "class_rank": 22,
        "projected_rank_center": 18800,
        "current_rank_center": 24000,
        "scores": {
          "chinese": 106,
          "math": 111,
          "english": 98,
          "physics": 72,
          "politics": 71,
          "history": 56,
          "pe": 60
        },
        "full_mark": 640
      },
      {
        "id": "example-exam-3",
        "label": "三模",
        "exam_date": "2027-03-25",
        "total_score": 581,
        "class_rank": 18,
        "projected_rank_center": 17500,
        "current_rank_center": 20200,
        "scores": {
          "chinese": 108,
          "math": 114,
          "english": 97,
          "physics": 75,
          "politics": 76,
          "history": 51,
          "pe": 60
        },
        "full_mark": 640
      }
    ],
    "target_benchmark": {
      "school": "西安市第六中学",
      "commuter_zone": "碑林区",
      "school_nature": "公办",
      "reference_year": 2026,
      "reference_score_text": "588 分",
      "reference_score_mid": 588,
      "reference_rank_approx": 16700,
      "reference_rank_text": "约 16,700 名",
      "plan_2026": 330,
      "plan_history": [
        {
          "year": 2026,
          "full_mark": 640,
          "plan": 330,
          "score_text": "588 分",
          "rank_text": "约 16,700 名"
        },
        {
          "year": 2025,
          "full_mark": 820,
          "plan": 320,
          "score_text": "728 分",
          "rank_text": "约 18,000 名"
        }
      ],
      "projected": {
        "bridge_note": "距 2026 参考线中心差约 2 分（约 800 名），稳住数学与物理优势并追回英语与历史失分即可切入稳妥带；2027 届具体录取走势待当年招生计划公布后复核。"
      },
      "current": {
        "bridge_note": "按本次 581 卷面分直算，距 2026 参考线中心差约 7 分（约 3,500 名）；2027 届具体录取走势待当年招生计划公布后复核。"
      }
    },
    "actions": [
      {
        "title": "锁定 2 科提分重点",
        "text": "英语（97/120）专项突破阅读与完形，历史（51/60）复盘单场失分题型，追回 6–8 分即可稳步上移区间。"
      },
      {
        "title": "盯住目标校冲刺线",
        "text": "西安市第六中学 2026 统招参考 588 分（约 16,700 名），待 2027 年招生计划公布后再复核当年名额变化。"
      },
      {
        "title": "区统考补录全区名次",
        "text": "下一次参加区/市统考后录入全区名次，可进一步收窄预估区间。"
      }
    ]
  }
}
