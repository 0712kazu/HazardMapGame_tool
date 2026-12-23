$hzd=$ARGV[0];
$type=$ARGV[1];
$lf=$ARGV[2];
$inf=sprintf("hzd_%s.dat",$hzd);
$outf=sprintf("hzd_%s.csv",$hzd);
open(ID,"hzd_id.dat") || die "Can't open hzd_id.dat\n";
open(OUT,">$outf") || die "Can't open $outf";
while(<ID>){
	s/\s+$//;
	@fld=split(/,/,$_);
	$all_id{$fld[0]}=1;
	$land{$fld[0]}=$fld[1];
}
close(ID);

if(-e $inf){
	open(IN,"$inf") || die "Can' open $inf\n";
	while(<IN>){
		s/\s+$//;
		@fld=split(/,/,$_);
		$landp=1;
		if($lf == 1){
			$landp=$land{$fld[0]}/100;
		}
		$total{$fld[0]}=$total{$fld[0]}+($fld[1]/$landp);				# 値を陸域割合で割る（陸域内での割合にする）タイル内の割合を合計していく
		$count{$fld[0]}=$count{$fld[0]}+1;
	}
	close(IN);
	if($type ne 'number'){												# 合計値でのタイルのランクを決める
		foreach $key (sort(keys(%total))){
			if($type eq 'total'){
				$average=$total{$key};									# タイル内の合計値を評価値($average)にセット
			}
			if($type eq 'average'){
				$average=$total{$key}/$count{$key};						# タイル内の平均値を評価値($average)にセット
			}
			if($idj{$average} eq ''){
				$idj{$average}=$key;
			}
			else{
				$idj{$average}=sprintf("%s,%s",$idj{$average},$key);	# タイル内の合計値が等しい場合に同じランクにするために、合計値が等しいタイルをグループ化、@idj（キーは合計値）にタイル番号をリスト化する
			}
			$sum=$sum+$average;											# 全てのタイルの合計値の合計
		}
		$mae_per=0;
		foreach $ave (sort{$a<=>$b}(keys(%idj))){
			@ids=split(/,/,$idj{$ave});
			$len=@ids;
			for($i=0;$i<$len;$i++){
				$total_ave=$total_ave+$ave;								# $total_aveに値が小さいタイルから順番に、そこまでの合計値を足して行く（値が同じ複数タイルの場合は、複数分をまとめて足していく）
			}
			for($i=0;$i<$len;$i++){
				$id=$ids[$i];
				$per=$total_ave/$sum;
				$lank{$id}=0;
				if($per > 0){
					$lank{$id}=1;
				}
				if($per > 0.1){
					$lank{$id}=2;
				}
				if($per > 0.3){
					$lank{$id}=3;
				}
				if($per > 0.5){
					$lank{$id}=4;
				}
				if($per > 0.7){
					$lank{$id}=5;
				}
				if($per > 0.9 and $mae_per > 0.7){
					$lank{$id}=6;										# lank=5が無いのにlank=6が出てこない（その場合lank=5が最高になる）ようにしている
				}
				$mae_per=$per;
#				print "$id,$ave,$total_ave,$per,$lank{$id}\n";
			}
		}
	}
}
foreach $key (sort{$a<=>$b}(keys(%all_id))){
	if($type eq 'number'){
		$vvv=$count{$key}+0;											# タイル内の件数を出力値($vvv)にセット
	}
	else{
		$vvv=$lank{$key}+0;												# タイルのランクを出力値($vvv)にセット
	}
#	print OUT "$key,$vvv\n";
	print OUT "$key,$vvv,$total{$key}\n";
}
