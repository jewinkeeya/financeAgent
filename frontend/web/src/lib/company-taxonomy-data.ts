// This file is generated from the official National Bureau of Statistics workbook.
// Source: https://www.stats.gov.cn/xxgk/tjbz/gjtjbz/202008/P020260313580013614412.xlsx

import { type LocaleCode } from "./company-profile-types";

export type CompanyIndustryNode = {
  code: string;
  label: string;
  parentCode: string | null;
  labels?: Partial<Record<LocaleCode, string>>;
};

export const COMPANY_INDUSTRY_NODES: readonly CompanyIndustryNode[] = [
  {
    code: 'A',
    label: '农、林、牧、渔业',
    parentCode: null,
  },
  {
    code: '01',
    label: '农业',
    parentCode: 'A',
  },
  {
    code: '011',
    label: '谷物种植',
    parentCode: '01',
  },
  {
    code: '012',
    label: '豆类、油料和薯类种植',
    parentCode: '01',
  },
  {
    code: '013',
    label: '棉、麻、糖、烟草种植',
    parentCode: '01',
  },
  {
    code: '014',
    label: '蔬菜、食用菌及园艺作物种植',
    parentCode: '01',
  },
  {
    code: '015',
    label: '水果种植',
    parentCode: '01',
  },
  {
    code: '016',
    label: '坚果、含油果、香料和饮料作物种植',
    parentCode: '01',
  },
  {
    code: '017',
    label: '中药材种植',
    parentCode: '01',
  },
  {
    code: '018',
    label: '草种植及割草',
    parentCode: '01',
  },
  {
    code: '019',
    label: '其他农业',
    parentCode: '01',
  },
  {
    code: '02',
    label: '林业',
    parentCode: 'A',
  },
  {
    code: '021',
    label: '林木育种和育苗',
    parentCode: '02',
  },
  {
    code: '022',
    label: '造林和更新',
    parentCode: '02',
  },
  {
    code: '023',
    label: '森林经营、管护和改培',
    parentCode: '02',
  },
  {
    code: '024',
    label: '木材和竹材采运',
    parentCode: '02',
  },
  {
    code: '025',
    label: '林产品采集',
    parentCode: '02',
  },
  {
    code: '03',
    label: '畜牧业',
    parentCode: 'A',
  },
  {
    code: '031',
    label: '牲畜饲养',
    parentCode: '03',
  },
  {
    code: '032',
    label: '家禽饲养',
    parentCode: '03',
  },
  {
    code: '033',
    label: '狩猎和捕捉动物',
    parentCode: '03',
  },
  {
    code: '039',
    label: '其他畜牧业',
    parentCode: '03',
  },
  {
    code: '04',
    label: '渔业',
    parentCode: 'A',
  },
  {
    code: '041',
    label: '水产养殖',
    parentCode: '04',
  },
  {
    code: '042',
    label: '水产捕捞',
    parentCode: '04',
  },
  {
    code: '05',
    label: '农、林、牧、渔专业及辅助性活动',
    parentCode: 'A',
  },
  {
    code: '051',
    label: '农业专业及辅助性活动',
    parentCode: '05',
  },
  {
    code: '052',
    label: '林业专业及辅助性活动',
    parentCode: '05',
  },
  {
    code: '053',
    label: '畜牧专业及辅助性活动',
    parentCode: '05',
  },
  {
    code: '054',
    label: '渔业专业及辅助性活动',
    parentCode: '05',
  },
  {
    code: 'B',
    label: '采矿业',
    parentCode: null,
  },
  {
    code: '06',
    label: '煤炭开采和洗选业',
    parentCode: 'B',
  },
  {
    code: '061',
    label: '烟煤和无烟煤开采洗选',
    parentCode: '06',
  },
  {
    code: '062',
    label: '褐煤开采洗选',
    parentCode: '06',
  },
  {
    code: '069',
    label: '其他煤炭采选',
    parentCode: '06',
  },
  {
    code: '07',
    label: '石油和天然气开采业',
    parentCode: 'B',
  },
  {
    code: '071',
    label: '石油开采',
    parentCode: '07',
  },
  {
    code: '072',
    label: '天然气开采',
    parentCode: '07',
  },
  {
    code: '08',
    label: '黑色金属矿采选业',
    parentCode: 'B',
  },
  {
    code: '081',
    label: '铁矿采选',
    parentCode: '08',
  },
  {
    code: '082',
    label: '锰矿、铬矿采选',
    parentCode: '08',
  },
  {
    code: '089',
    label: '其他黑色金属矿采选',
    parentCode: '08',
  },
  {
    code: '09',
    label: '有色金属矿采选业',
    parentCode: 'B',
  },
  {
    code: '091',
    label: '常用有色金属矿采选',
    parentCode: '09',
  },
  {
    code: '092',
    label: '贵金属矿采选',
    parentCode: '09',
  },
  {
    code: '093',
    label: '稀有稀土金属矿采选',
    parentCode: '09',
  },
  {
    code: '10',
    label: '非金属矿采选业',
    parentCode: 'B',
  },
  {
    code: '101',
    label: '土砂石开采',
    parentCode: '10',
  },
  {
    code: '102',
    label: '化学矿开采',
    parentCode: '10',
  },
  {
    code: '103',
    label: '采盐',
    parentCode: '10',
  },
  {
    code: '109',
    label: '石棉及其他非金属矿采选',
    parentCode: '10',
  },
  {
    code: '11',
    label: '开采专业及辅助性活动',
    parentCode: 'B',
  },
  {
    code: '111',
    label: '煤炭开采和洗选专业及辅助性活动',
    parentCode: '11',
  },
  {
    code: '112',
    label: '石油和天然气开采专业及辅助性活动',
    parentCode: '11',
  },
  {
    code: '119',
    label: '其他开采专业及辅助性活动',
    parentCode: '11',
  },
  {
    code: '12',
    label: '其他采矿业',
    parentCode: 'B',
  },
  {
    code: '120',
    label: '其他采矿业',
    parentCode: '12',
  },
  {
    code: 'C',
    label: '制造业',
    parentCode: null,
  },
  {
    code: '13',
    label: '农副食品加工业',
    parentCode: 'C',
  },
  {
    code: '131',
    label: '谷物磨制',
    parentCode: '13',
  },
  {
    code: '132',
    label: '饲料加工',
    parentCode: '13',
  },
  {
    code: '133',
    label: '植物油加工',
    parentCode: '13',
  },
  {
    code: '134',
    label: '制糖业',
    parentCode: '13',
  },
  {
    code: '135',
    label: '屠宰及肉类加工',
    parentCode: '13',
  },
  {
    code: '136',
    label: '水产品加工',
    parentCode: '13',
  },
  {
    code: '137',
    label: '蔬菜、菌类、水果和坚果加工',
    parentCode: '13',
  },
  {
    code: '139',
    label: '其他农副食品加工',
    parentCode: '13',
  },
  {
    code: '14',
    label: '食品制造业',
    parentCode: 'C',
  },
  {
    code: '141',
    label: '焙烤食品制造',
    parentCode: '14',
  },
  {
    code: '142',
    label: '糖果、巧克力及蜜饯制造',
    parentCode: '14',
  },
  {
    code: '143',
    label: '方便食品制造',
    parentCode: '14',
  },
  {
    code: '144',
    label: '乳制品制造',
    parentCode: '14',
  },
  {
    code: '145',
    label: '罐头食品制造',
    parentCode: '14',
  },
  {
    code: '146',
    label: '调味品、发酵制品制造',
    parentCode: '14',
  },
  {
    code: '149',
    label: '其他食品制造',
    parentCode: '14',
  },
  {
    code: '15',
    label: '酒、饮料和精制茶制造业',
    parentCode: 'C',
  },
  {
    code: '151',
    label: '酒的制造',
    parentCode: '15',
  },
  {
    code: '152',
    label: '饮料制造',
    parentCode: '15',
  },
  {
    code: '153',
    label: '精制茶加工',
    parentCode: '15',
  },
  {
    code: '16',
    label: '烟草制品业',
    parentCode: 'C',
  },
  {
    code: '161',
    label: '烟叶复烤',
    parentCode: '16',
  },
  {
    code: '162',
    label: '卷烟制造',
    parentCode: '16',
  },
  {
    code: '169',
    label: '其他烟草制品制造',
    parentCode: '16',
  },
  {
    code: '17',
    label: '纺织业',
    parentCode: 'C',
  },
  {
    code: '171',
    label: '棉纺织及印染精加工',
    parentCode: '17',
  },
  {
    code: '172',
    label: '毛纺织及染整精加工',
    parentCode: '17',
  },
  {
    code: '173',
    label: '麻纺织及染整精加工',
    parentCode: '17',
  },
  {
    code: '174',
    label: '丝绢纺织及印染精加工',
    parentCode: '17',
  },
  {
    code: '175',
    label: '化纤织造及印染精加工',
    parentCode: '17',
  },
  {
    code: '176',
    label: '针织或钩针编织物及其制品制造',
    parentCode: '17',
  },
  {
    code: '177',
    label: '家用纺织制成品制造',
    parentCode: '17',
  },
  {
    code: '178',
    label: '产业用纺织制成品制造',
    parentCode: '17',
  },
  {
    code: '18',
    label: '纺织服装、服饰业',
    parentCode: 'C',
  },
  {
    code: '181',
    label: '机织服装制造',
    parentCode: '18',
  },
  {
    code: '182',
    label: '针织或钩针编织服装制造',
    parentCode: '18',
  },
  {
    code: '183',
    label: '服饰制造',
    parentCode: '18',
  },
  {
    code: '19',
    label: '皮革、毛皮、羽毛及其制品和制鞋业',
    parentCode: 'C',
  },
  {
    code: '191',
    label: '皮革鞣制加工',
    parentCode: '19',
  },
  {
    code: '192',
    label: '皮革制品制造',
    parentCode: '19',
  },
  {
    code: '193',
    label: '毛皮鞣制及制品加工',
    parentCode: '19',
  },
  {
    code: '194',
    label: '羽毛（绒）加工及制品制造',
    parentCode: '19',
  },
  {
    code: '195',
    label: '制鞋业',
    parentCode: '19',
  },
  {
    code: '20',
    label: '木材加工和木、竹、藤、棕、草制品业',
    parentCode: 'C',
  },
  {
    code: '201',
    label: '木材加工',
    parentCode: '20',
  },
  {
    code: '202',
    label: '人造板制造',
    parentCode: '20',
  },
  {
    code: '203',
    label: '木质制品制造',
    parentCode: '20',
  },
  {
    code: '204',
    label: '竹、藤、棕、草等制品制造',
    parentCode: '20',
  },
  {
    code: '21',
    label: '家具制造业',
    parentCode: 'C',
  },
  {
    code: '211',
    label: '木质家具制造',
    parentCode: '21',
  },
  {
    code: '212',
    label: '竹、藤家具制造',
    parentCode: '21',
  },
  {
    code: '213',
    label: '金属家具制造',
    parentCode: '21',
  },
  {
    code: '214',
    label: '塑料家具制造',
    parentCode: '21',
  },
  {
    code: '219',
    label: '其他家具制造',
    parentCode: '21',
  },
  {
    code: '22',
    label: '造纸和纸制品业',
    parentCode: 'C',
  },
  {
    code: '221',
    label: '纸浆制造',
    parentCode: '22',
  },
  {
    code: '222',
    label: '造纸',
    parentCode: '22',
  },
  {
    code: '223',
    label: '纸制品制造',
    parentCode: '22',
  },
  {
    code: '23',
    label: '印刷和记录媒介复制业',
    parentCode: 'C',
  },
  {
    code: '231',
    label: '印刷',
    parentCode: '23',
  },
  {
    code: '232',
    label: '装订及印刷相关服务',
    parentCode: '23',
  },
  {
    code: '233',
    label: '记录媒介复制',
    parentCode: '23',
  },
  {
    code: '24',
    label: '文教、工美、体育和娱乐用品制造业',
    parentCode: 'C',
  },
  {
    code: '241',
    label: '文教办公用品制造',
    parentCode: '24',
  },
  {
    code: '242',
    label: '乐器制造',
    parentCode: '24',
  },
  {
    code: '243',
    label: '工艺美术及礼仪用品制造',
    parentCode: '24',
  },
  {
    code: '244',
    label: '体育用品制造',
    parentCode: '24',
  },
  {
    code: '245',
    label: '玩具制造',
    parentCode: '24',
  },
  {
    code: '246',
    label: '游艺器材及娱乐用品制造',
    parentCode: '24',
  },
  {
    code: '25',
    label: '石油、煤炭及其他燃料加工业',
    parentCode: 'C',
  },
  {
    code: '251',
    label: '精炼石油产品制造',
    parentCode: '25',
  },
  {
    code: '252',
    label: '煤炭加工',
    parentCode: '25',
  },
  {
    code: '253',
    label: '核燃料加工',
    parentCode: '25',
  },
  {
    code: '254',
    label: '生物质燃料加工',
    parentCode: '25',
  },
  {
    code: '26',
    label: '化学原料和化学制品制造业',
    parentCode: 'C',
  },
  {
    code: '261',
    label: '基础化学原料制造',
    parentCode: '26',
  },
  {
    code: '262',
    label: '肥料制造',
    parentCode: '26',
  },
  {
    code: '263',
    label: '农药制造',
    parentCode: '26',
  },
  {
    code: '264',
    label: '涂料、油墨、颜料及类似产品制造',
    parentCode: '26',
  },
  {
    code: '265',
    label: '合成材料制造',
    parentCode: '26',
  },
  {
    code: '266',
    label: '专用化学产品制造',
    parentCode: '26',
  },
  {
    code: '267',
    label: '炸药、火工及焰火产品制造',
    parentCode: '26',
  },
  {
    code: '268',
    label: '日用化学产品制造',
    parentCode: '26',
  },
  {
    code: '27',
    label: '医药制造业',
    parentCode: 'C',
  },
  {
    code: '271',
    label: '化学药品原料药制造',
    parentCode: '27',
  },
  {
    code: '272',
    label: '化学药品制剂制造',
    parentCode: '27',
  },
  {
    code: '273',
    label: '中药饮片加工',
    parentCode: '27',
  },
  {
    code: '274',
    label: '中成药生产',
    parentCode: '27',
  },
  {
    code: '275',
    label: '兽用药品制造',
    parentCode: '27',
  },
  {
    code: '276',
    label: '生物药品制品制造',
    parentCode: '27',
  },
  {
    code: '277',
    label: '卫生材料及医药用品制造',
    parentCode: '27',
  },
  {
    code: '278',
    label: '药用辅料及包装材料制造',
    parentCode: '27',
  },
  {
    code: '28',
    label: '化学纤维制造业',
    parentCode: 'C',
  },
  {
    code: '281',
    label: '纤维素纤维原料及纤维制造',
    parentCode: '28',
  },
  {
    code: '282',
    label: '合成纤维制造',
    parentCode: '28',
  },
  {
    code: '283',
    label: '生物基材料制造',
    parentCode: '28',
  },
  {
    code: '29',
    label: '橡胶和塑料制品业',
    parentCode: 'C',
  },
  {
    code: '291',
    label: '橡胶制品业',
    parentCode: '29',
  },
  {
    code: '292',
    label: '塑料制品业',
    parentCode: '29',
  },
  {
    code: '30',
    label: '非金属矿物制品业',
    parentCode: 'C',
  },
  {
    code: '301',
    label: '水泥、石灰和石膏制造',
    parentCode: '30',
  },
  {
    code: '302',
    label: '石膏、水泥制品及类似制品制造',
    parentCode: '30',
  },
  {
    code: '303',
    label: '砖瓦、石材等建筑材料制造',
    parentCode: '30',
  },
  {
    code: '304',
    label: '玻璃制造',
    parentCode: '30',
  },
  {
    code: '305',
    label: '玻璃制品制造',
    parentCode: '30',
  },
  {
    code: '306',
    label: '玻璃纤维和玻璃纤维增强塑料制品制造',
    parentCode: '30',
  },
  {
    code: '307',
    label: '陶瓷制品制造',
    parentCode: '30',
  },
  {
    code: '308',
    label: '耐火材料制品制造',
    parentCode: '30',
  },
  {
    code: '309',
    label: '石墨及其他非金属矿物制品制造',
    parentCode: '30',
  },
  {
    code: '31',
    label: '黑色金属冶炼和压延加工业',
    parentCode: 'C',
  },
  {
    code: '311',
    label: '炼铁',
    parentCode: '31',
  },
  {
    code: '312',
    label: '炼钢',
    parentCode: '31',
  },
  {
    code: '313',
    label: '钢压延加工',
    parentCode: '31',
  },
  {
    code: '314',
    label: '铁合金冶炼',
    parentCode: '31',
  },
  {
    code: '32',
    label: '有色金属冶炼和压延加工业',
    parentCode: 'C',
  },
  {
    code: '321',
    label: '常用有色金属冶炼',
    parentCode: '32',
  },
  {
    code: '322',
    label: '贵金属冶炼',
    parentCode: '32',
  },
  {
    code: '323',
    label: '稀有稀土金属冶炼',
    parentCode: '32',
  },
  {
    code: '324',
    label: '有色金属合金制造',
    parentCode: '32',
  },
  {
    code: '325',
    label: '有色金属压延加工',
    parentCode: '32',
  },
  {
    code: '33',
    label: '金属制品业',
    parentCode: 'C',
  },
  {
    code: '331',
    label: '结构性金属制品制造',
    parentCode: '33',
  },
  {
    code: '332',
    label: '金属工具制造',
    parentCode: '33',
  },
  {
    code: '333',
    label: '集装箱及金属包装容器制造',
    parentCode: '33',
  },
  {
    code: '334',
    label: '金属丝绳及其制品制造',
    parentCode: '33',
  },
  {
    code: '335',
    label: '建筑、安全用金属制品制造',
    parentCode: '33',
  },
  {
    code: '336',
    label: '金属表面处理及热处理加工',
    parentCode: '33',
  },
  {
    code: '337',
    label: '搪瓷制品制造',
    parentCode: '33',
  },
  {
    code: '338',
    label: '金属制日用品制造',
    parentCode: '33',
  },
  {
    code: '339',
    label: '铸造及其他金属制品制造',
    parentCode: '33',
  },
  {
    code: '34',
    label: '通用设备制造业',
    parentCode: 'C',
  },
  {
    code: '341',
    label: '锅炉及原动设备制造',
    parentCode: '34',
  },
  {
    code: '342',
    label: '金属加工机械制造',
    parentCode: '34',
  },
  {
    code: '343',
    label: '物料搬运设备制造',
    parentCode: '34',
  },
  {
    code: '344',
    label: '泵、阀门、压缩机及类似机械制造',
    parentCode: '34',
  },
  {
    code: '345',
    label: '轴承、齿轮和传动部件制造',
    parentCode: '34',
  },
  {
    code: '346',
    label: '烘炉、风机、包装等设备制造',
    parentCode: '34',
  },
  {
    code: '347',
    label: '文化、办公用机械制造',
    parentCode: '34',
  },
  {
    code: '348',
    label: '通用零部件制造',
    parentCode: '34',
  },
  {
    code: '349',
    label: '其他通用设备制造业',
    parentCode: '34',
  },
  {
    code: '35',
    label: '专用设备制造业',
    parentCode: 'C',
  },
  {
    code: '351',
    label: '采矿、冶金、建筑专用设备制造',
    parentCode: '35',
  },
  {
    code: '352',
    label: '化工、木材、非金属加工专用设备制造',
    parentCode: '35',
  },
  {
    code: '353',
    label: '食品、饮料、烟草及饲料生产专用设备制造',
    parentCode: '35',
  },
  {
    code: '354',
    label: '印刷、制药、日化及日用品生产专用设备制造',
    parentCode: '35',
  },
  {
    code: '355',
    label: '纺织、服装和皮革加工专用设备制造',
    parentCode: '35',
  },
  {
    code: '356',
    label: '电子和电工机械专用设备制造',
    parentCode: '35',
  },
  {
    code: '357',
    label: '农、林、牧、渔专用机械制造',
    parentCode: '35',
  },
  {
    code: '358',
    label: '医疗仪器设备及器械制造',
    parentCode: '35',
  },
  {
    code: '359',
    label: '环保、邮政、社会公共服务及其他专用设备制造',
    parentCode: '35',
  },
  {
    code: '36',
    label: '汽车制造业',
    parentCode: 'C',
  },
  {
    code: '361',
    label: '汽车整车制造',
    parentCode: '36',
  },
  {
    code: '362',
    label: '汽车用发动机制造',
    parentCode: '36',
  },
  {
    code: '363',
    label: '改装汽车制造',
    parentCode: '36',
  },
  {
    code: '364',
    label: '低速汽车制造',
    parentCode: '36',
  },
  {
    code: '365',
    label: '电车制造',
    parentCode: '36',
  },
  {
    code: '366',
    label: '汽车车身、挂车制造',
    parentCode: '36',
  },
  {
    code: '367',
    label: '汽车零部件及配件制造',
    parentCode: '36',
  },
  {
    code: '37',
    label: '铁路、船舶、航空航天和其他运输设备制造业',
    parentCode: 'C',
  },
  {
    code: '371',
    label: '铁路运输设备制造',
    parentCode: '37',
  },
  {
    code: '372',
    label: '城市轨道交通设备制造',
    parentCode: '37',
  },
  {
    code: '373',
    label: '船舶及相关装置制造',
    parentCode: '37',
  },
  {
    code: '374',
    label: '航空、航天器及设备制造',
    parentCode: '37',
  },
  {
    code: '375',
    label: '摩托车制造',
    parentCode: '37',
  },
  {
    code: '376',
    label: '自行车和残疾人座车制造',
    parentCode: '37',
  },
  {
    code: '377',
    label: '助动车制造',
    parentCode: '37',
  },
  {
    code: '378',
    label: '非公路休闲车及零配件制造',
    parentCode: '37',
  },
  {
    code: '379',
    label: '潜水救捞及其他未列明运输设备制造',
    parentCode: '37',
  },
  {
    code: '38',
    label: '电气机械和器材制造业',
    parentCode: 'C',
  },
  {
    code: '381',
    label: '电机制造',
    parentCode: '38',
  },
  {
    code: '382',
    label: '输配电及控制设备制造',
    parentCode: '38',
  },
  {
    code: '383',
    label: '电线、电缆、光缆及电工器材制造',
    parentCode: '38',
  },
  {
    code: '384',
    label: '电池制造',
    parentCode: '38',
  },
  {
    code: '385',
    label: '家用电力器具制造',
    parentCode: '38',
  },
  {
    code: '386',
    label: '非电力家用器具制造',
    parentCode: '38',
  },
  {
    code: '387',
    label: '照明器具制造',
    parentCode: '38',
  },
  {
    code: '389',
    label: '其他电气机械及器材制造',
    parentCode: '38',
  },
  {
    code: '39',
    label: '计算机、通信和其他电子设备制造业',
    parentCode: 'C',
  },
  {
    code: '391',
    label: '计算机制造',
    parentCode: '39',
  },
  {
    code: '392',
    label: '通信设备制造',
    parentCode: '39',
  },
  {
    code: '393',
    label: '广播电视设备制造',
    parentCode: '39',
  },
  {
    code: '394',
    label: '雷达及配套设备制造',
    parentCode: '39',
  },
  {
    code: '395',
    label: '非专业视听设备制造',
    parentCode: '39',
  },
  {
    code: '396',
    label: '智能消费设备制造',
    parentCode: '39',
  },
  {
    code: '397',
    label: '电子器件制造',
    parentCode: '39',
  },
  {
    code: '398',
    label: '电子元件及电子专用材料制造',
    parentCode: '39',
  },
  {
    code: '399',
    label: '其他电子设备制造',
    parentCode: '39',
  },
  {
    code: '40',
    label: '仪器仪表制造业',
    parentCode: 'C',
  },
  {
    code: '401',
    label: '通用仪器仪表制造',
    parentCode: '40',
  },
  {
    code: '402',
    label: '专用仪器仪表制造',
    parentCode: '40',
  },
  {
    code: '403',
    label: '钟表与计时仪器制造',
    parentCode: '40',
  },
  {
    code: '404',
    label: '光学仪器制造',
    parentCode: '40',
  },
  {
    code: '405',
    label: '衡器制造',
    parentCode: '40',
  },
  {
    code: '409',
    label: '其他仪器仪表制造业',
    parentCode: '40',
  },
  {
    code: '41',
    label: '其他制造业',
    parentCode: 'C',
  },
  {
    code: '411',
    label: '日用杂品制造',
    parentCode: '41',
  },
  {
    code: '412',
    label: '核辐射加工',
    parentCode: '41',
  },
  {
    code: '419',
    label: '其他未列明制造业',
    parentCode: '41',
  },
  {
    code: '42',
    label: '废弃资源综合利用业',
    parentCode: 'C',
  },
  {
    code: '421',
    label: '金属废料和碎屑加工处理',
    parentCode: '42',
  },
  {
    code: '422',
    label: '非金属废料和碎屑加工处理',
    parentCode: '42',
  },
  {
    code: '43',
    label: '金属制品、机械和设备修理业',
    parentCode: 'C',
  },
  {
    code: '431',
    label: '金属制品修理',
    parentCode: '43',
  },
  {
    code: '432',
    label: '通用设备修理',
    parentCode: '43',
  },
  {
    code: '433',
    label: '专用设备修理',
    parentCode: '43',
  },
  {
    code: '434',
    label: '铁路、船舶、航空航天等运输设备修理',
    parentCode: '43',
  },
  {
    code: '435',
    label: '电气设备修理',
    parentCode: '43',
  },
  {
    code: '436',
    label: '仪器仪表修理',
    parentCode: '43',
  },
  {
    code: '439',
    label: '其他机械和设备修理业',
    parentCode: '43',
  },
  {
    code: 'D',
    label: '电力、热力、燃气及水生产和供应业',
    parentCode: null,
  },
  {
    code: '44',
    label: '电力、热力生产和供应业',
    parentCode: 'D',
  },
  {
    code: '441',
    label: '电力生产',
    parentCode: '44',
  },
  {
    code: '442',
    label: '电力供应',
    parentCode: '44',
  },
  {
    code: '443',
    label: '热力生产和供应',
    parentCode: '44',
  },
  {
    code: '45',
    label: '燃气生产和供应业',
    parentCode: 'D',
  },
  {
    code: '451',
    label: '燃气生产和供应业',
    parentCode: '45',
  },
  {
    code: '452',
    label: '生物质燃气生产和供应业',
    parentCode: '45',
  },
  {
    code: '46',
    label: '水的生产和供应业',
    parentCode: 'D',
  },
  {
    code: '461',
    label: '自来水生产和供应',
    parentCode: '46',
  },
  {
    code: '462',
    label: '污水处理及其再生利用',
    parentCode: '46',
  },
  {
    code: '463',
    label: '海水淡化处理',
    parentCode: '46',
  },
  {
    code: '469',
    label: '其他水的处理、利用与分配',
    parentCode: '46',
  },
  {
    code: 'E',
    label: '建筑业',
    parentCode: null,
  },
  {
    code: '47',
    label: '房屋建筑业',
    parentCode: 'E',
  },
  {
    code: '471',
    label: '住宅房屋建筑',
    parentCode: '47',
  },
  {
    code: '472',
    label: '体育场馆建筑',
    parentCode: '47',
  },
  {
    code: '479',
    label: '其他房屋建筑业',
    parentCode: '47',
  },
  {
    code: '48',
    label: '土木工程建筑业',
    parentCode: 'E',
  },
  {
    code: '481',
    label: '铁路、道路、隧道和桥梁工程建筑',
    parentCode: '48',
  },
  {
    code: '482',
    label: '水利和水运工程建筑',
    parentCode: '48',
  },
  {
    code: '483',
    label: '海洋工程建筑',
    parentCode: '48',
  },
  {
    code: '484',
    label: '工矿工程建筑',
    parentCode: '48',
  },
  {
    code: '485',
    label: '架线和管道工程建筑',
    parentCode: '48',
  },
  {
    code: '486',
    label: '节能环保工程施工',
    parentCode: '48',
  },
  {
    code: '487',
    label: '电力工程施工',
    parentCode: '48',
  },
  {
    code: '489',
    label: '其他土木工程建筑',
    parentCode: '48',
  },
  {
    code: '49',
    label: '建筑安装业',
    parentCode: 'E',
  },
  {
    code: '491',
    label: '电气安装',
    parentCode: '49',
  },
  {
    code: '492',
    label: '管道和设备安装',
    parentCode: '49',
  },
  {
    code: '499',
    label: '其他建筑安装业',
    parentCode: '49',
  },
  {
    code: '50',
    label: '建筑装饰、装修和其他建筑业',
    parentCode: 'E',
  },
  {
    code: '501',
    label: '建筑装饰和装修业',
    parentCode: '50',
  },
  {
    code: '502',
    label: '建筑物拆除和场地准备活动',
    parentCode: '50',
  },
  {
    code: '503',
    label: '提供施工设备服务',
    parentCode: '50',
  },
  {
    code: '509',
    label: '其他未列明建筑业',
    parentCode: '50',
  },
  {
    code: 'F',
    label: '批发和零售业',
    parentCode: null,
  },
  {
    code: '51',
    label: '批发业',
    parentCode: 'F',
  },
  {
    code: '511',
    label: '农、林、牧、渔产品批发',
    parentCode: '51',
  },
  {
    code: '512',
    label: '食品、饮料及烟草制品批发',
    parentCode: '51',
  },
  {
    code: '513',
    label: '纺织、服装及家庭用品批发',
    parentCode: '51',
  },
  {
    code: '514',
    label: '文化、体育用品及器材批发',
    parentCode: '51',
  },
  {
    code: '515',
    label: '医药及医疗器材批发',
    parentCode: '51',
  },
  {
    code: '516',
    label: '矿产品、建材及化工产品批发',
    parentCode: '51',
  },
  {
    code: '517',
    label: '机械设备、五金产品及电子产品批发',
    parentCode: '51',
  },
  {
    code: '518',
    label: '贸易经纪与代理',
    parentCode: '51',
  },
  {
    code: '519',
    label: '其他批发业',
    parentCode: '51',
  },
  {
    code: '52',
    label: '零售业',
    parentCode: 'F',
  },
  {
    code: '521',
    label: '综合零售',
    parentCode: '52',
  },
  {
    code: '522',
    label: '食品、饮料及烟草制品专门零售',
    parentCode: '52',
  },
  {
    code: '523',
    label: '纺织、服装及日用品专门零售',
    parentCode: '52',
  },
  {
    code: '524',
    label: '文化、体育用品及器材专门零售',
    parentCode: '52',
  },
  {
    code: '525',
    label: '医药及医疗器材专门零售',
    parentCode: '52',
  },
  {
    code: '526',
    label: '汽车、摩托车、零配件和燃料及其他动力销售',
    parentCode: '52',
  },
  {
    code: '527',
    label: '家用电器及电子产品专门零售',
    parentCode: '52',
  },
  {
    code: '528',
    label: '五金、家具及室内装饰材料专门零售',
    parentCode: '52',
  },
  {
    code: '529',
    label: '货摊、无店铺及其他零售业',
    parentCode: '52',
  },
  {
    code: 'G',
    label: '交通运输、仓储和邮政业',
    parentCode: null,
  },
  {
    code: '53',
    label: '铁路运输业',
    parentCode: 'G',
  },
  {
    code: '531',
    label: '铁路旅客运输',
    parentCode: '53',
  },
  {
    code: '532',
    label: '铁路货物运输',
    parentCode: '53',
  },
  {
    code: '533',
    label: '铁路运输辅助活动',
    parentCode: '53',
  },
  {
    code: '54',
    label: '道路运输业',
    parentCode: 'G',
  },
  {
    code: '541',
    label: '城市公共交通运输',
    parentCode: '54',
  },
  {
    code: '542',
    label: '公路旅客运输',
    parentCode: '54',
  },
  {
    code: '543',
    label: '道路货物运输',
    parentCode: '54',
  },
  {
    code: '544',
    label: '道路运输辅助活动',
    parentCode: '54',
  },
  {
    code: '55',
    label: '水上运输业',
    parentCode: 'G',
  },
  {
    code: '551',
    label: '水上旅客运输',
    parentCode: '55',
  },
  {
    code: '552',
    label: '水上货物运输',
    parentCode: '55',
  },
  {
    code: '553',
    label: '水上运输辅助活动',
    parentCode: '55',
  },
  {
    code: '56',
    label: '航空运输业',
    parentCode: 'G',
  },
  {
    code: '561',
    label: '航空客货运输',
    parentCode: '56',
  },
  {
    code: '562',
    label: '通用航空服务',
    parentCode: '56',
  },
  {
    code: '563',
    label: '航空运输辅助活动',
    parentCode: '56',
  },
  {
    code: '57',
    label: '管道运输业',
    parentCode: 'G',
  },
  {
    code: '571',
    label: '海底管道运输',
    parentCode: '57',
  },
  {
    code: '572',
    label: '陆地管道运输',
    parentCode: '57',
  },
  {
    code: '58',
    label: '多式联运和运输代理业',
    parentCode: 'G',
  },
  {
    code: '581',
    label: '多式联运',
    parentCode: '58',
  },
  {
    code: '582',
    label: '运输代理业',
    parentCode: '58',
  },
  {
    code: '59',
    label: '装卸搬运和仓储业',
    parentCode: 'G',
  },
  {
    code: '591',
    label: '装卸搬运',
    parentCode: '59',
  },
  {
    code: '592',
    label: '通用仓储',
    parentCode: '59',
  },
  {
    code: '593',
    label: '低温仓储',
    parentCode: '59',
  },
  {
    code: '594',
    label: '危险品仓储',
    parentCode: '59',
  },
  {
    code: '595',
    label: '谷物、棉花等农产品仓储',
    parentCode: '59',
  },
  {
    code: '596',
    label: '中药材仓储',
    parentCode: '59',
  },
  {
    code: '599',
    label: '其他仓储业',
    parentCode: '59',
  },
  {
    code: '60',
    label: '邮政业',
    parentCode: 'G',
  },
  {
    code: '601',
    label: '邮政基本服务',
    parentCode: '60',
  },
  {
    code: '602',
    label: '快递服务',
    parentCode: '60',
  },
  {
    code: '609',
    label: '其他寄递服务',
    parentCode: '60',
  },
  {
    code: 'H',
    label: '住宿和餐饮业',
    parentCode: null,
  },
  {
    code: '61',
    label: '住宿业',
    parentCode: 'H',
  },
  {
    code: '611',
    label: '旅游饭店',
    parentCode: '61',
  },
  {
    code: '612',
    label: '一般旅馆',
    parentCode: '61',
  },
  {
    code: '613',
    label: '民宿服务',
    parentCode: '61',
  },
  {
    code: '614',
    label: '露营地服务',
    parentCode: '61',
  },
  {
    code: '619',
    label: '其他住宿业',
    parentCode: '61',
  },
  {
    code: '62',
    label: '餐饮业',
    parentCode: 'H',
  },
  {
    code: '621',
    label: '正餐服务',
    parentCode: '62',
  },
  {
    code: '622',
    label: '快餐服务',
    parentCode: '62',
  },
  {
    code: '623',
    label: '饮料及冷饮服务',
    parentCode: '62',
  },
  {
    code: '624',
    label: '餐饮配送及外卖送餐服务',
    parentCode: '62',
  },
  {
    code: '629',
    label: '其他餐饮业',
    parentCode: '62',
  },
  {
    code: 'I',
    label: '信息传输、软件和信息技术服务业',
    parentCode: null,
  },
  {
    code: '63',
    label: '电信、广播电视和卫星传输服务',
    parentCode: 'I',
  },
  {
    code: '631',
    label: '电信',
    parentCode: '63',
  },
  {
    code: '632',
    label: '广播电视传输服务',
    parentCode: '63',
  },
  {
    code: '633',
    label: '卫星传输服务',
    parentCode: '63',
  },
  {
    code: '64',
    label: '互联网和相关服务',
    parentCode: 'I',
  },
  {
    code: '641',
    label: '互联网接入及相关服务',
    parentCode: '64',
  },
  {
    code: '642',
    label: '互联网信息服务',
    parentCode: '64',
  },
  {
    code: '643',
    label: '互联网平台',
    parentCode: '64',
  },
  {
    code: '644',
    label: '互联网安全服务',
    parentCode: '64',
  },
  {
    code: '645',
    label: '互联网数据服务',
    parentCode: '64',
  },
  {
    code: '649',
    label: '其他互联网服务',
    parentCode: '64',
  },
  {
    code: '65',
    label: '软件和信息技术服务业',
    parentCode: 'I',
  },
  {
    code: '651',
    label: '软件开发',
    parentCode: '65',
  },
  {
    code: '652',
    label: '集成电路设计',
    parentCode: '65',
  },
  {
    code: '653',
    label: '信息系统集成和物联网技术服务',
    parentCode: '65',
  },
  {
    code: '654',
    label: '运行维护服务',
    parentCode: '65',
  },
  {
    code: '655',
    label: '信息处理和存储支持服务',
    parentCode: '65',
  },
  {
    code: '656',
    label: '信息技术咨询服务',
    parentCode: '65',
  },
  {
    code: '657',
    label: '数字内容服务',
    parentCode: '65',
  },
  {
    code: '659',
    label: '其他信息技术服务业',
    parentCode: '65',
  },
  {
    code: 'J',
    label: '金融业',
    parentCode: null,
  },
  {
    code: '66',
    label: '货币金融服务',
    parentCode: 'J',
  },
  {
    code: '661',
    label: '中央银行服务',
    parentCode: '66',
  },
  {
    code: '662',
    label: '货币银行服务',
    parentCode: '66',
  },
  {
    code: '663',
    label: '非货币银行服务',
    parentCode: '66',
  },
  {
    code: '664',
    label: '银行理财服务',
    parentCode: '66',
  },
  {
    code: '665',
    label: '银行监管服务',
    parentCode: '66',
  },
  {
    code: '67',
    label: '资本市场服务',
    parentCode: 'J',
  },
  {
    code: '671',
    label: '证券市场服务',
    parentCode: '67',
  },
  {
    code: '672',
    label: '公开募集证券投资基金',
    parentCode: '67',
  },
  {
    code: '673',
    label: '非公开募集证券投资基金',
    parentCode: '67',
  },
  {
    code: '674',
    label: '期货市场服务',
    parentCode: '67',
  },
  {
    code: '675',
    label: '证券期货监管服务',
    parentCode: '67',
  },
  {
    code: '676',
    label: '资本投资服务',
    parentCode: '67',
  },
  {
    code: '679',
    label: '其他资本市场服务',
    parentCode: '67',
  },
  {
    code: '68',
    label: '保险业',
    parentCode: 'J',
  },
  {
    code: '681',
    label: '人身保险',
    parentCode: '68',
  },
  {
    code: '682',
    label: '财产保险',
    parentCode: '68',
  },
  {
    code: '683',
    label: '再保险',
    parentCode: '68',
  },
  {
    code: '684',
    label: '商业养老金',
    parentCode: '68',
  },
  {
    code: '685',
    label: '保险中介服务',
    parentCode: '68',
  },
  {
    code: '686',
    label: '保险资产管理',
    parentCode: '68',
  },
  {
    code: '687',
    label: '保险监管服务',
    parentCode: '68',
  },
  {
    code: '689',
    label: '其他保险活动',
    parentCode: '68',
  },
  {
    code: '69',
    label: '其他金融业',
    parentCode: 'J',
  },
  {
    code: '691',
    label: '金融信托与管理服务',
    parentCode: '69',
  },
  {
    code: '692',
    label: '控股公司服务',
    parentCode: '69',
  },
  {
    code: '693',
    label: '非金融机构支付服务',
    parentCode: '69',
  },
  {
    code: '694',
    label: '金融信息服务',
    parentCode: '69',
  },
  {
    code: '695',
    label: '金融资产管理公司',
    parentCode: '69',
  },
  {
    code: '699',
    label: '其他未列明金融业',
    parentCode: '69',
  },
  {
    code: 'K',
    label: '房地产业',
    parentCode: null,
  },
  {
    code: '70',
    label: '房地产业',
    parentCode: 'K',
  },
  {
    code: '701',
    label: '房地产开发经营',
    parentCode: '70',
  },
  {
    code: '702',
    label: '物业管理',
    parentCode: '70',
  },
  {
    code: '703',
    label: '房地产中介服务',
    parentCode: '70',
  },
  {
    code: '704',
    label: '房地产租赁经营',
    parentCode: '70',
  },
  {
    code: '709',
    label: '其他房地产业',
    parentCode: '70',
  },
  {
    code: 'L',
    label: '租赁和商务服务业',
    parentCode: null,
  },
  {
    code: '71',
    label: '租赁业',
    parentCode: 'L',
  },
  {
    code: '711',
    label: '机械设备经营租赁',
    parentCode: '71',
  },
  {
    code: '712',
    label: '文体设备和用品出租',
    parentCode: '71',
  },
  {
    code: '713',
    label: '日用品出租',
    parentCode: '71',
  },
  {
    code: '72',
    label: '商务服务业',
    parentCode: 'L',
  },
  {
    code: '721',
    label: '组织管理服务',
    parentCode: '72',
  },
  {
    code: '722',
    label: '综合管理服务',
    parentCode: '72',
  },
  {
    code: '723',
    label: '法律服务',
    parentCode: '72',
  },
  {
    code: '724',
    label: '咨询与调查',
    parentCode: '72',
  },
  {
    code: '725',
    label: '广告业',
    parentCode: '72',
  },
  {
    code: '726',
    label: '人力资源服务',
    parentCode: '72',
  },
  {
    code: '727',
    label: '安全保护服务',
    parentCode: '72',
  },
  {
    code: '728',
    label: '会议、展览及相关服务',
    parentCode: '72',
  },
  {
    code: '729',
    label: '其他商务服务业',
    parentCode: '72',
  },
  {
    code: 'M',
    label: '科学研究和技术服务业',
    parentCode: null,
  },
  {
    code: '73',
    label: '研究和试验发展',
    parentCode: 'M',
  },
  {
    code: '731',
    label: '自然科学研究和试验发展',
    parentCode: '73',
  },
  {
    code: '732',
    label: '工程和技术研究和试验发展',
    parentCode: '73',
  },
  {
    code: '733',
    label: '农业科学研究和试验发展',
    parentCode: '73',
  },
  {
    code: '734',
    label: '医学研究和试验发展',
    parentCode: '73',
  },
  {
    code: '735',
    label: '社会人文科学研究',
    parentCode: '73',
  },
  {
    code: '74',
    label: '专业技术服务业',
    parentCode: 'M',
  },
  {
    code: '741',
    label: '气象服务',
    parentCode: '74',
  },
  {
    code: '742',
    label: '地震服务',
    parentCode: '74',
  },
  {
    code: '743',
    label: '海洋服务',
    parentCode: '74',
  },
  {
    code: '744',
    label: '测绘地理信息服务',
    parentCode: '74',
  },
  {
    code: '745',
    label: '质检技术服务',
    parentCode: '74',
  },
  {
    code: '746',
    label: '环境与生态监测检测服务',
    parentCode: '74',
  },
  {
    code: '747',
    label: '地质勘查',
    parentCode: '74',
  },
  {
    code: '748',
    label: '工程技术与设计服务',
    parentCode: '74',
  },
  {
    code: '749',
    label: '工业与专业设计及其他专业技术服务',
    parentCode: '74',
  },
  {
    code: '75',
    label: '科技推广和应用服务业',
    parentCode: 'M',
  },
  {
    code: '751',
    label: '技术推广服务',
    parentCode: '75',
  },
  {
    code: '752',
    label: '知识产权服务',
    parentCode: '75',
  },
  {
    code: '753',
    label: '科技中介服务',
    parentCode: '75',
  },
  {
    code: '754',
    label: '创业空间服务',
    parentCode: '75',
  },
  {
    code: '759',
    label: '其他科技推广服务业',
    parentCode: '75',
  },
  {
    code: 'N',
    label: '水利、环境和公共设施管理业',
    parentCode: null,
  },
  {
    code: '76',
    label: '水利管理业',
    parentCode: 'N',
  },
  {
    code: '761',
    label: '防洪除涝设施管理',
    parentCode: '76',
  },
  {
    code: '762',
    label: '水资源管理',
    parentCode: '76',
  },
  {
    code: '763',
    label: '天然水收集与分配',
    parentCode: '76',
  },
  {
    code: '764',
    label: '水文服务',
    parentCode: '76',
  },
  {
    code: '769',
    label: '其他水利管理业',
    parentCode: '76',
  },
  {
    code: '77',
    label: '生态保护和环境治理业',
    parentCode: 'N',
  },
  {
    code: '771',
    label: '生态保护',
    parentCode: '77',
  },
  {
    code: '772',
    label: '环境治理业',
    parentCode: '77',
  },
  {
    code: '78',
    label: '公共设施管理业',
    parentCode: 'N',
  },
  {
    code: '781',
    label: '市政设施管理',
    parentCode: '78',
  },
  {
    code: '782',
    label: '环境卫生管理',
    parentCode: '78',
  },
  {
    code: '783',
    label: '城乡市容管理',
    parentCode: '78',
  },
  {
    code: '784',
    label: '绿化管理',
    parentCode: '78',
  },
  {
    code: '785',
    label: '城市公园管理',
    parentCode: '78',
  },
  {
    code: '786',
    label: '游览景区管理',
    parentCode: '78',
  },
  {
    code: '79',
    label: '土地管理业',
    parentCode: 'N',
  },
  {
    code: '791',
    label: '土地整治服务',
    parentCode: '79',
  },
  {
    code: '792',
    label: '土地调查评估服务',
    parentCode: '79',
  },
  {
    code: '793',
    label: '土地登记服务',
    parentCode: '79',
  },
  {
    code: '794',
    label: '土地登记代理服务',
    parentCode: '79',
  },
  {
    code: '799',
    label: '其他土地管理服务',
    parentCode: '79',
  },
  {
    code: 'O',
    label: '居民服务、修理和其他服务业',
    parentCode: null,
  },
  {
    code: '80',
    label: '居民服务业',
    parentCode: 'O',
  },
  {
    code: '801',
    label: '家庭服务',
    parentCode: '80',
  },
  {
    code: '802',
    label: '托儿所服务',
    parentCode: '80',
  },
  {
    code: '803',
    label: '洗染服务',
    parentCode: '80',
  },
  {
    code: '804',
    label: '理发及美容服务',
    parentCode: '80',
  },
  {
    code: '805',
    label: '洗浴和保健养生服务',
    parentCode: '80',
  },
  {
    code: '806',
    label: '摄影扩印服务',
    parentCode: '80',
  },
  {
    code: '807',
    label: '婚姻服务',
    parentCode: '80',
  },
  {
    code: '808',
    label: '殡葬服务',
    parentCode: '80',
  },
  {
    code: '809',
    label: '其他居民服务业',
    parentCode: '80',
  },
  {
    code: '81',
    label: '机动车、电子产品和日用产品修理业',
    parentCode: 'O',
  },
  {
    code: '811',
    label: '汽车、摩托车等修理与维护',
    parentCode: '81',
  },
  {
    code: '812',
    label: '计算机和办公设备维修',
    parentCode: '81',
  },
  {
    code: '813',
    label: '家用电器修理',
    parentCode: '81',
  },
  {
    code: '819',
    label: '其他日用产品修理业',
    parentCode: '81',
  },
  {
    code: '82',
    label: '其他服务业',
    parentCode: 'O',
  },
  {
    code: '821',
    label: '清洁服务',
    parentCode: '82',
  },
  {
    code: '822',
    label: '宠物服务',
    parentCode: '82',
  },
  {
    code: '829',
    label: '其他未列明服务业',
    parentCode: '82',
  },
  {
    code: 'P',
    label: '教育',
    parentCode: null,
  },
  {
    code: '83',
    label: '教育',
    parentCode: 'P',
  },
  {
    code: '831',
    label: '学前教育',
    parentCode: '83',
  },
  {
    code: '832',
    label: '初等教育',
    parentCode: '83',
  },
  {
    code: '833',
    label: '中等教育',
    parentCode: '83',
  },
  {
    code: '834',
    label: '高等教育',
    parentCode: '83',
  },
  {
    code: '835',
    label: '特殊教育',
    parentCode: '83',
  },
  {
    code: '839',
    label: '技能培训、教育辅助及其他教育',
    parentCode: '83',
  },
  {
    code: 'Q',
    label: '卫生和社会工作',
    parentCode: null,
  },
  {
    code: '84',
    label: '卫生',
    parentCode: 'Q',
  },
  {
    code: '841',
    label: '医院',
    parentCode: '84',
  },
  {
    code: '842',
    label: '基层医疗卫生服务',
    parentCode: '84',
  },
  {
    code: '843',
    label: '专业公共卫生服务',
    parentCode: '84',
  },
  {
    code: '849',
    label: '其他卫生活动',
    parentCode: '84',
  },
  {
    code: '85',
    label: '社会工作',
    parentCode: 'Q',
  },
  {
    code: '851',
    label: '提供住宿社会工作',
    parentCode: '85',
  },
  {
    code: '852',
    label: '不提供住宿社会工作',
    parentCode: '85',
  },
  {
    code: 'R',
    label: '文化、体育和娱乐业',
    parentCode: null,
  },
  {
    code: '86',
    label: '新闻和出版业',
    parentCode: 'R',
  },
  {
    code: '861',
    label: '新闻业',
    parentCode: '86',
  },
  {
    code: '862',
    label: '出版业',
    parentCode: '86',
  },
  {
    code: '87',
    label: '广播、电视、电影和录音制作业',
    parentCode: 'R',
  },
  {
    code: '871',
    label: '广播',
    parentCode: '87',
  },
  {
    code: '872',
    label: '电视',
    parentCode: '87',
  },
  {
    code: '873',
    label: '影视节目制作',
    parentCode: '87',
  },
  {
    code: '874',
    label: '广播电视集成播控',
    parentCode: '87',
  },
  {
    code: '875',
    label: '电影和广播电视节目发行',
    parentCode: '87',
  },
  {
    code: '876',
    label: '电影放映',
    parentCode: '87',
  },
  {
    code: '877',
    label: '录音制作',
    parentCode: '87',
  },
  {
    code: '88',
    label: '文化艺术业',
    parentCode: 'R',
  },
  {
    code: '881',
    label: '文艺创作与表演',
    parentCode: '88',
  },
  {
    code: '882',
    label: '艺术表演场馆',
    parentCode: '88',
  },
  {
    code: '883',
    label: '图书馆与档案馆',
    parentCode: '88',
  },
  {
    code: '884',
    label: '文物及非物质文化遗产保护',
    parentCode: '88',
  },
  {
    code: '885',
    label: '博物馆',
    parentCode: '88',
  },
  {
    code: '886',
    label: '烈士陵园、纪念馆',
    parentCode: '88',
  },
  {
    code: '887',
    label: '群众文体活动',
    parentCode: '88',
  },
  {
    code: '889',
    label: '其他文化艺术业',
    parentCode: '88',
  },
  {
    code: '89',
    label: '体育',
    parentCode: 'R',
  },
  {
    code: '891',
    label: '体育组织',
    parentCode: '89',
  },
  {
    code: '892',
    label: '体育场地设施管理',
    parentCode: '89',
  },
  {
    code: '893',
    label: '健身休闲活动',
    parentCode: '89',
  },
  {
    code: '899',
    label: '其他体育',
    parentCode: '89',
  },
  {
    code: '90',
    label: '娱乐业',
    parentCode: 'R',
  },
  {
    code: '901',
    label: '室内娱乐活动',
    parentCode: '90',
  },
  {
    code: '902',
    label: '游乐园',
    parentCode: '90',
  },
  {
    code: '903',
    label: '休闲观光活动',
    parentCode: '90',
  },
  {
    code: '904',
    label: '彩票活动',
    parentCode: '90',
  },
  {
    code: '905',
    label: '文化体育娱乐活动与经纪代理服务',
    parentCode: '90',
  },
  {
    code: '909',
    label: '其他娱乐业',
    parentCode: '90',
  },
  {
    code: 'S',
    label: '公共管理、社会保障和社会组织',
    parentCode: null,
  },
  {
    code: '91',
    label: '中国共产党机关',
    parentCode: 'S',
  },
  {
    code: '910',
    label: '中国共产党机关',
    parentCode: '91',
  },
  {
    code: '92',
    label: '国家机构',
    parentCode: 'S',
  },
  {
    code: '921',
    label: '国家权力机构',
    parentCode: '92',
  },
  {
    code: '922',
    label: '国家行政机构',
    parentCode: '92',
  },
  {
    code: '923',
    label: '人民法院和人民检察院',
    parentCode: '92',
  },
  {
    code: '929',
    label: '其他国家机构',
    parentCode: '92',
  },
  {
    code: '93',
    label: '人民政协、民主党派',
    parentCode: 'S',
  },
  {
    code: '931',
    label: '人民政协',
    parentCode: '93',
  },
  {
    code: '932',
    label: '民主党派',
    parentCode: '93',
  },
  {
    code: '94',
    label: '社会保障',
    parentCode: 'S',
  },
  {
    code: '941',
    label: '基本保险',
    parentCode: '94',
  },
  {
    code: '942',
    label: '补充保险',
    parentCode: '94',
  },
  {
    code: '949',
    label: '其他社会保障',
    parentCode: '94',
  },
  {
    code: '95',
    label: '群众团体、社会团体和其他成员组织',
    parentCode: 'S',
  },
  {
    code: '951',
    label: '群众团体',
    parentCode: '95',
  },
  {
    code: '952',
    label: '社会团体',
    parentCode: '95',
  },
  {
    code: '953',
    label: '基金会',
    parentCode: '95',
  },
  {
    code: '954',
    label: '宗教组织',
    parentCode: '95',
  },
  {
    code: '96',
    label: '基层群众自治组织',
    parentCode: 'S',
  },
  {
    code: '961',
    label: '社区居民自治组织',
    parentCode: '96',
  },
  {
    code: '962',
    label: '村民自治组织',
    parentCode: '96',
  },
  {
    code: 'T',
    label: '国际组织',
    parentCode: null,
  },
  {
    code: '97',
    label: '国际组织',
    parentCode: 'T',
  },
  {
    code: '970',
    label: '国际组织',
    parentCode: '97',
  },
] as const;

export const COMPANY_INDUSTRY_NODE_COUNT = 590 as const;
